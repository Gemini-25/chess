#!/usr/bin/env python3
"""Milestone 2 engine checks: determinism, exact node accounting and
robustness of the alpha-beta family, all through plain UCI.

Development tool. It needs python-chess (legality cross-check, game ends)
and the release binary of the engine:

    .venv/bin/python tools/m2_engine_checks.py                 # everything
    .venv/bin/python tools/m2_engine_checks.py --only nodes,clock
    .venv/bin/python tools/m2_engine_checks.py --only selfplay --games 300
    .venv/bin/python tools/m2_engine_checks.py --only baseline --m1-engine <M1 binary>

A complete run takes about three minutes. Every section draws its cases
from `--seed`, so a failure can be repeated; each failure line carries the
options, the profile, the position and the go command that produced it.
At most two engine processes search at the same time (`--jobs`).

Sections (see `SECTIONS` at the bottom):

    nodes      go nodes N: node count <= N (== N unless the tree ended),
               legal bestmove, legal PV, final info line directly before
               bestmove, no internal-error line
    clock      NodeClock budgets (tiny ones included): node count <= the
               per-move allowance of the interface contract
    repeat     identical output for identical (profile, seed, budget): two
               fresh processes, after ucinewgame, after unrelated work
    referee    referee answers do not depend on Seed, DrawScore, abilities,
               personality or on what was searched before
    seed       the seed changes play only when noise is on
    talent     a stage-0 talent block changes nothing; an awakened talent
               plays like its all-20 twin; calc, diligence, name and unknown
               keys change nothing; missing members mean the documented
               defaults; clamped values play like the clamped profile
    book       opening-knowledge moves: nodes 0, book line, 8 x B cap, no
               dependence on seed, abilities or earlier searches
    malformed  broken profiles and hostile option values never crash
    weird      unusual but legal positions never produce an internal error
    fenfuzz    random material on random squares: whatever FEN the engine
               accepts must be evaluated and searched without internal error
    baseline   the baseline family against a Milestone 1 binary (--m1-engine)
    deep       league-size budgets (B = 20000, up to 250000 nodes per move):
               caps, full use of the budget, two fresh processes agree
    stop       stop / isready during searches, wall-clock searches end in time
    selfplay   random-profile self-play on the node clock (default 300
               games) with full bookkeeping, plus replays in fresh processes

The exit code is 0 when no check failed.
"""

import argparse
import hashlib
import json
import os
import queue
import random
import re
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import chess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_ENGINE = os.path.join(
    ROOT, "engine", "target", "release", "cec-engine.exe" if os.name == "nt" else "cec-engine"
)

ABILITIES = ["calc", "vision", "focus", "mental", "opening", "endgame", "positional", "memory", "diligence"]
AXES = ["aggression", "materialism", "structure", "trade", "contempt", "budget_habit"]
FLAWS = ["none", "glass_mental", "endgame", "budget_binge"]
GROUPS = [
    "material", "piece_square", "mobility", "king_safety", "king_attack", "pawn_structure",
    "passed_pawns", "rooks", "minors", "space", "threats", "tempo",
]
STYLE_WINDOW_BY_STAGE = [20, 25, 30, 35]
BOOK_FACTOR = 8

NPS_TIME = re.compile(r" nps \d+ time \d+")


# --------------------------------------------------------------------------
# Reporting
# --------------------------------------------------------------------------


class Report:
    def __init__(self, max_per_title=6):
        self.lock = threading.Lock()
        self.failures = {}  # title -> [detail]
        self.counts = {}  # section -> number of checks
        self.events = {}  # what the searches did (coverage)
        self.max_per_title = max_per_title
        self.section = "?"

    def count(self, n=1):
        with self.lock:
            self.counts[self.section] = self.counts.get(self.section, 0) + n

    def seen(self, what):
        """Counts an event, to show that the checks were not vacuous."""
        with self.lock:
            self.events[what] = self.events.get(what, 0) + 1

    def fail(self, title, detail):
        with self.lock:
            key = f"[{self.section}] {title}"
            bucket = self.failures.setdefault(key, [])
            bucket.append(detail)
            if len(bucket) <= self.max_per_title:
                print(f"FAIL {key}\n     {detail}", flush=True)

    def check(self, ok, title, detail):
        self.count()
        if not ok:
            self.fail(title, detail() if callable(detail) else detail)
        return ok

    def summary(self):
        print("\n==== summary ====")
        for section, n in self.counts.items():
            print(f"  {section:10s} {n} checks")
        if self.events:
            print("searches seen: " + ", ".join(f"{k} {v}" for k, v in sorted(self.events.items())))
        if not self.failures:
            print("no failures")
            return 0
        print(f"{len(self.failures)} kinds of failure:")
        for key, bucket in self.failures.items():
            print(f"  {key}: {len(bucket)} time(s)")
        return 1


# --------------------------------------------------------------------------
# Engine process
# --------------------------------------------------------------------------


class EngineProblem(Exception):
    pass


# Engines that did not leave within 10 s of `quit`, and engines that left
# with a non-zero exit code (filled by `Engine.close`, reported at the end).
SLOW_QUITS = []
BAD_EXITS = []


class Search:
    """Everything one `go` printed."""

    def __init__(self, lines):
        self.lines = lines
        self.norm = [NPS_TIME.sub("", l) for l in lines]
        self.bestmove = None
        self.final = None  # last non-string info line
        self.final_index = None
        self.strings = {}
        self.notes = []
        for i, l in enumerate(lines):
            if l.startswith("bestmove"):
                parts = l.split()
                self.bestmove = parts[1] if len(parts) > 1 else None
            elif l.startswith("info string "):
                text = l[len("info string "):]
                self.notes.append(text)
                for tok in text.split():
                    if "=" in tok:
                        k, v = tok.split("=", 1)
                        self.strings[k] = v
            elif l.startswith("info "):
                self.final = l
                self.final_index = i
        self.nodes = None
        self.depth = None
        self.score = None  # ("cp"|"mate", int)
        self.pv = []
        if self.final:
            t = self.final.split()
            try:
                if "nodes" in t:
                    self.nodes = int(t[t.index("nodes") + 1])
                if "depth" in t:
                    self.depth = int(t[t.index("depth") + 1])
                if "score" in t:
                    i = t.index("score")
                    self.score = (t[i + 1], int(t[i + 2]))
                if "pv" in t:
                    self.pv = t[t.index("pv") + 1:]
            except (ValueError, IndexError):
                pass

    @property
    def book(self):
        return self.strings.get("book") == "1"


class Engine:
    def __init__(self, path, tag="engine"):
        self.path = path
        self.tag = tag
        self.stderr_file = tempfile.TemporaryFile()
        self.proc = subprocess.Popen(
            [path], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.stderr_file, bufsize=0
        )
        self.q = queue.Queue()
        self.log = []
        self.thread = threading.Thread(target=self._pump, daemon=True)
        self.thread.start()

    def _pump(self):
        buf = b""
        while True:
            try:
                chunk = self.proc.stdout.read(65536)
            except (OSError, ValueError):
                chunk = b""
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                self.q.put(line.decode("utf-8", "replace").rstrip("\r"))
        self.q.put(None)

    def send(self, line):
        self.send_raw(line.encode("utf-8") + b"\n")
        self.log.append("> " + (line if len(line) < 300 else line[:300] + "..."))

    def send_raw(self, data):
        try:
            self.proc.stdin.write(data)
            self.proc.stdin.flush()
        except (OSError, ValueError) as e:
            raise EngineProblem(f"{self.tag}: write failed ({e}); stderr: {self.stderr_text()}")

    def read_until(self, pred, timeout=60.0):
        lines = []
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise EngineProblem(f"{self.tag}: no answer within {timeout}s; got {lines[-5:]}")
            try:
                line = self.q.get(timeout=left)
            except queue.Empty:
                raise EngineProblem(f"{self.tag}: no answer within {timeout}s; got {lines[-5:]}")
            if line is None:
                raise EngineProblem(
                    f"{self.tag}: process ended (code {self.proc.poll()}); last lines {lines[-5:]}; "
                    f"stderr: {self.stderr_text()}"
                )
            lines.append(line)
            if pred(line):
                return lines

    def ready(self, timeout=60.0):
        """Sends isready and returns everything printed before readyok."""
        self.send("isready")
        return self.read_until(lambda l: l == "readyok", timeout)[:-1]

    def setopt(self, name, value):
        self.send(f"setoption name {name} value {value}")

    def configure(self, profile=None, seed=None, base_budget=None, node_clock=None, draw_score=None,
                  hash_mb=None, newgame=True):
        """Sets options (None = leave alone), then ucinewgame; returns the
        lines printed meanwhile."""
        if hash_mb is not None:
            self.setopt("Hash", hash_mb)
        if base_budget is not None:
            self.setopt("BaseBudget", base_budget)
        if node_clock is not None:
            self.setopt("NodeClock", "true" if node_clock else "false")
        if draw_score is not None:
            self.setopt("DrawScore", draw_score)
        if seed is not None:
            self.setopt("Seed", seed)
        if profile is not None:
            self.setopt("Profile", profile if isinstance(profile, str) else json.dumps(profile))
        if newgame:
            self.send("ucinewgame")
        return self.ready()

    def position(self, pos):
        fen, moves = pos
        cmd = "position startpos" if fen is None else f"position fen {fen}"
        if moves:
            cmd += " moves " + " ".join(moves)
        self.send(cmd)

    def go(self, args, timeout=120.0):
        self.send("go " + args)
        return Search(self.read_until(lambda l: l.startswith("bestmove"), timeout))

    def search(self, pos, args, timeout=120.0):
        self.position(pos)
        return self.go(args, timeout)

    def stderr_text(self):
        try:
            self.stderr_file.seek(0)
            return self.stderr_file.read().decode("utf-8", "replace")[-600:]
        except (OSError, ValueError):
            return ""

    def alive(self):
        return self.proc.poll() is None

    def close(self):
        try:
            if self.alive():
                try:
                    self.proc.stdin.write(b"quit\n")
                    self.proc.stdin.flush()
                    self.proc.stdin.close()
                except (OSError, ValueError):
                    pass
                try:
                    self.proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    SLOW_QUITS.append(self.tag)
                    self.proc.kill()
                    self.proc.wait()
                code = self.proc.returncode
                if code != 0 and self.tag not in SLOW_QUITS:
                    BAD_EXITS.append(f"{self.tag}: exit code {code}")
        finally:
            # The reader thread must be gone before the descriptor is closed:
            # otherwise it could read from a descriptor number that the next
            # engine process has already been given.
            self.thread.join(timeout=10)
            for stream in (self.proc.stdout, self.proc.stdin, self.stderr_file):
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass


# --------------------------------------------------------------------------
# Profiles and what the contract says about them
# --------------------------------------------------------------------------


def rand_profile(rng, referee=False, talent=None, noise=None):
    """A random valid alphabeta profile.

    talent: None = random choice, False = no talent block, or a dict.
    noise:  None = any, False = focus and mental 20, True = focus <= 12.
    """
    p = {"name": f"rnd{rng.randrange(10**6)}", "family": "alphabeta"}
    ab = {}
    for a in ABILITIES:
        r = rng.random()
        if r < 0.15:
            ab[a] = 1
        elif r < 0.30:
            ab[a] = 20
        elif r < 0.40:
            continue  # missing = 10
        else:
            ab[a] = rng.randint(1, 20)
    if noise is False:
        ab["focus"] = 20
        ab["mental"] = 20
    elif noise is True:
        ab["focus"] = rng.randint(1, 12)
    p["abilities"] = ab
    pers = {}
    for a in AXES:
        r = rng.random()
        if r < 0.15:
            pers[a] = -200
        elif r < 0.30:
            pers[a] = 200
        elif r < 0.45:
            continue
        else:
            pers[a] = rng.randint(-200, 200)
    if pers or rng.random() < 0.5:
        p["personality"] = pers
    if talent is None:
        r = rng.random()
        if r < 0.45:
            talent = False
        else:
            stage = rng.choice([0, 1, 1, 2, 2, 3, 3])
            talent = {"stage": stage, "pack_level": rng.choice([0, 0, 1, 2, 3, 3]), "flaw": rng.choice(FLAWS)}
            if rng.random() < 0.4:
                talent["style_window_cp"] = rng.randint(20, 50)
    if talent is not False:
        p["talent"] = dict(talent)
    if referee:
        p["referee"] = True
    if rng.random() < 0.25:
        p["eval_weights"] = {g: rng.choice([0, 500, 900, 1000, 1100, 1500, 4000]) for g in rng.sample(GROUPS, 3)}
    return p


def effective(profile):
    """The values the engine must use (interface contract items 2 and 5)."""
    ab = {a: 10 for a in ABILITIES}
    ab.update(profile.get("abilities") or {})
    pers = {a: 0 for a in AXES}
    pers.update(profile.get("personality") or {})
    t = profile.get("talent") or {}
    stage = t.get("stage", 0)
    flaw = t.get("flaw", "none")
    e = {
        "referee": bool(profile.get("referee", False)),
        "pack": t.get("pack_level", 0),
        "window": t.get("style_window_cp", STYLE_WINDOW_BY_STAGE[stage]),
        "tilt": -150,
    }
    if e["referee"]:
        e.update({a: 20 for a in ABILITIES})
        e.update({a: 0 for a in AXES})
        e["awakened"] = False
        return e
    e["awakened"] = stage >= 1
    if e["awakened"]:
        e.update({a: 20 for a in ABILITIES})
        e.update(pers)
        if flaw == "glass_mental":
            e["mental"] = 6
            e["tilt"] = -60
        elif flaw == "endgame":
            e["endgame"] = 3
        elif flaw == "budget_binge":
            e["budget_habit"] = -200
    else:
        e.update(ab)
        e.update(pers)
    return e


def book_moves(opening):
    return ((opening - 1) * 16 + 19) // 38


def allowance(remaining, increment, habit):
    if remaining <= 0:
        return 0
    return min(remaining, remaining * 40 // (1200 + 3 * habit) + max(0, increment))


def is_book(profile, pos, node_limit):
    e = effective(profile)
    return (not e["referee"]) and len(pos[1]) // 2 < book_moves(e["opening"]) and node_limit != 0


def noise_possible(profile, clocked):
    """Can the seed influence a search of this profile at all?"""
    e = effective(profile)
    if e["referee"]:
        return False
    if e["focus"] < 20:
        return True
    return clocked and e["mental"] < 20


# --------------------------------------------------------------------------
# Positions
# --------------------------------------------------------------------------

SPECIAL_FENS = [
    "6k1/5ppp/8/8/8/8/8/R3K3 w - - 0 1",  # mate in 1
    "r1bqkbnr/pppp1Qpp/2n5/4p3/4P3/8/PPPP1PPP/RNB1KBNR b KQkq - 0 4",  # one legal move
    "8/8/4k3/8/8/3K4/8/8 w - - 0 1",  # K v K
    "8/8/4k3/8/8/3K4/8/Q7 w - - 0 1",
    "8/8/4k3/8/8/3K4/8/R7 b - - 0 1",
    "8/8/4k3/8/8/3KBN2/8/8 w - - 0 1",
    "8/8/4k3/8/4P3/3K4/8/8 w - - 0 1",
    "8/8/4k3/8/8/3KNN2/8/8 w - - 0 1",
    "rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 3",  # en passant
    "r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1",
    "8/8/4k3/8/8/3K4/8/R7 w - - 99 80",  # one ply before the 50-move draw
    "8/8/4k3/8/8/3K4/8/R7 w - - 100 80",  # already a 50-move draw
    "8/8/4k3/8/8/3K4/8/R7 w - - 150 120",
    "4k3/P6P/8/8/8/8/p6p/4K3 w - - 0 1",  # promotions everywhere
    "r1bq1rk1/pp2bppp/2n1pn2/2pp4/2PP4/2N1PN2/PP2BPPP/R1BQ1RK1 w - - 0 8",
    "r2q1rk1/pp2bppp/2n1bn2/3p4/3P4/2NBBN2/PP3PPP/R2Q1RK1 w - - 4 11",
    "2r3k1/5ppp/p3p3/1p1pP3/3P4/P1P2Q2/1q3PPP/3R2K1 w - - 0 25",
    "8/5k2/8/5P2/5K2/8/8/8 w - - 0 60",
    "8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1",
    "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1",
    "rnbq1k1r/pp1Pbppp/2p5/8/2B5/8/PPP1NnPP/RNBQK2R w KQ - 1 8",
    "7k/8/8/8/8/8/8/K5R1 w - - 0 1",
    "k7/8/2K5/8/8/8/8/7R w - - 0 1",  # mate in 2
    "5rk1/5ppp/8/8/8/7P/5PP1/3q2K1 w - - 0 1",  # in check, one escape
]

TERMINAL_FENS = [
    "7k/6Q1/6K1/8/8/8/8/8 b - - 0 1",  # checkmate
    "7k/5Q2/6K1/8/8/8/8/8 b - - 0 1",  # stalemate
]

# Legal but unusual material (promotions): every evaluation table must cope.
WEIRD_FENS = [
    "6k1/5ppp/8/8/8/8/QQQQQQ2/QQQQK3 w - - 0 1",
    "qqqqkqqq/qqq2qqq/8/8/8/8/8/4K3 w - - 0 1",
    "4k3/8/8/8/8/8/NNNNNNNN/NNNNK1NN w - - 0 1",
    "bbbbkbbb/bbbbbbbb/8/8/8/8/8/4K3 b - - 0 1",
    "rrrrkrrr/rrr2rrr/8/8/8/8/8/4K3 w - - 0 1",
    "4k3/pppppppp/8/8/8/8/PPPPPPPP/4K3 w - - 0 1",
    "4k3/8/8/8/8/8/8/RRRRKRRR w - - 0 1",
    "7k/6pp/8/8/8/8/8/KQQQQQQ1 w - - 0 1",
    "8/8/8/8/8/1k6/8/K1nnnnnn w - - 0 1",
    "k7/pp6/8/8/8/8/8/KBBBBBBB w - - 0 1",
    "k7/pp6/8/8/8/8/BBBBBBBB/K7 b - - 0 1",
    "8/PPPPPPPP/8/8/8/8/8/k6K w - - 0 1",
    "k6K/8/8/8/8/8/pppppppp/8 b - - 0 1",
    "rnbqkbnr/pppppppp/8/8/8/8/8/4K3 w kq - 0 1",
    "4k3/8/8/8/8/8/PPPPPPPP/RNBQKBNR b KQ - 0 1",
    "q3k2q/8/8/8/8/8/8/Q3K2Q w - - 0 1",
    "4k3/8/8/2pPp3/8/8/8/4K3 w - c6 0 2",
    "nnnnknnn/nnnnnnnn/8/8/8/8/NNNNNNNN/NNNNKNNN w - - 0 1",
    "qqqqkqqq/8/8/8/8/8/8/QQQQKQQQ w - - 0 1",
    "4k3/8/8/8/8/8/8/4K2R w K - 0 1",
    "8/8/8/8/8/8/k1K4p/8 w - - 0 1",
    "8/8/8/8/8/k7/p6P/K7 w - - 0 1",
    "8/8/8/8/7P/1k6/1p6/1K6 w - - 30 90",
    "1k6/1P6/1K6/8/8/8/7p/8 b - - 0 1",
]


def validate_fens():
    """The tool's own positions must be legal chess positions; otherwise
    the engine (rightly) refuses them and keeps the previous position."""
    bad = []
    for fen in SPECIAL_FENS + TERMINAL_FENS:
        b = chess.Board(fen)
        if not b.is_valid():
            bad.append(fen)
    for fen in SPECIAL_FENS:
        if not chess.Board(fen).legal_moves.count():
            bad.append(fen)
    if bad:
        raise SystemExit(f"invalid test positions in the tool: {bad}")


def random_positions(rng, count, max_plies=140):
    """Positions reached by random legal moves from the start position, as
    (fen or None, moves): some with their history, some as a bare FEN."""
    out = []
    while len(out) < count:
        board = chess.Board()
        moves = []
        n = rng.choice([0, 1, 2, 3, 5, 8, 12, 16, 17, 20, 30, 40, 60, 90, max_plies])
        for _ in range(n):
            legal = list(board.legal_moves)
            if not legal:
                break
            # A mild preference for captures keeps material changing.
            caps = [m for m in legal if board.is_capture(m)]
            m = rng.choice(caps) if caps and rng.random() < 0.3 else rng.choice(legal)
            board.push(m)
            moves.append(m.uci())
        if board.is_game_over():
            continue
        if rng.random() < 0.35 and moves:
            out.append((board.fen(), []))
        elif rng.random() < 0.3 and len(moves) > 4:
            # History split: a FEN in the middle plus the remaining moves.
            cut = rng.randrange(1, len(moves))
            b2 = chess.Board()
            for u in moves[:cut]:
                b2.push_uci(u)
            out.append((b2.fen(), moves[cut:]))
        else:
            out.append((None, moves))
    return out


def board_of(pos):
    fen, moves = pos
    board = chess.Board() if fen is None else chess.Board(fen)
    for u in moves:
        board.push_uci(u)
    return board


def pos_text(pos):
    fen, moves = pos
    return ("startpos" if fen is None else f"fen {fen}") + (" moves " + " ".join(moves) if moves else "")


def repro(profile, pos, go, seed=None, base=None, clock=None, extra=""):
    parts = []
    if base is not None:
        parts.append(f"BaseBudget={base}")
    if clock is not None:
        parts.append(f"NodeClock={'true' if clock else 'false'}")
    if seed is not None:
        parts.append(f"Seed={seed}")
    return (
        f"{' '.join(parts)} Profile={json.dumps(profile) if not isinstance(profile, str) else profile} | "
        f"position {pos_text(pos)} | go {go} {extra}"
    )


# --------------------------------------------------------------------------
# Checks shared by several sections
# --------------------------------------------------------------------------


def check_search(rep, s, pos, profile, node_cap, where, expect_book=None, base=None):
    """Structural checks of one search answer. `node_cap` is the hard cap
    the contract gives this search (None = no node limit)."""
    board = board_of(pos)
    legal = [m.uci() for m in board.legal_moves]
    ok = True

    def chk(cond, title, detail=""):
        nonlocal ok
        if not rep.check(cond, title, lambda: f"{detail} :: {where()}"):
            ok = False

    internal = [n for n in s.notes if "internal error" in n]
    chk(not internal, "internal error reported by the engine", f"{internal}")
    rep.seen("all")
    for key in ("stop", "style", "tilt", "reason"):
        if key in s.strings:
            rep.seen(f"{key}={s.strings[key]}")
    if s.book:
        rep.seen("book")
    if s.score is not None and s.score[0] == "mate":
        rep.seen("mate score")
    if len(legal) == 1:
        rep.seen("single reply")
    if not legal:
        chk(s.bestmove == "0000", "no legal move but bestmove is not 0000", f"bestmove {s.bestmove}")
        chk(s.nodes == 0, "no legal move but nodes is not 0", f"nodes {s.nodes}")
        return ok
    chk(s.bestmove in legal, "illegal bestmove", f"bestmove {s.bestmove}")
    chk(s.final is not None and s.nodes is not None, "no final info line with a node count", f"{s.lines[-3:]}")
    if s.final is None or s.nodes is None:
        return ok
    chk(
        len(s.lines) >= 2 and s.lines[-2] == s.final,
        "final info line is not directly before bestmove",
        f"{s.lines[-3:]}",
    )
    if expect_book is None:
        expect_book = is_book(profile, pos, node_cap)
    chk(s.book == expect_book, "opening-knowledge move expected/unexpected",
        f"book={s.book} expected={expect_book}")
    if s.book:
        chk(s.nodes == 0, "book move does not report nodes 0", f"nodes {s.nodes}")
        prev = s.lines[s.final_index - 1] if s.final_index else ""
        m = re.fullmatch(r"info string book=1 realnodes=(\d+)", prev)
        chk(m is not None, "book line is not directly before the final info line", f"{s.lines[-4:]}")
        if m and base is not None:
            chk(int(m.group(1)) <= BOOK_FACTOR * base, "book search above 8 x BaseBudget",
                f"realnodes {m.group(1)} base {base}")
            chk(int(m.group(1)) == BOOK_FACTOR * base or s.strings.get("stop") in ("depth", "stop", "time"),
                "book search did not use 8 x BaseBudget and did not say why",
                f"realnodes {m.group(1)} base {base} stop={s.strings.get('stop')}")
    elif node_cap is not None:
        chk(s.nodes <= node_cap, "node count above the hard cap", f"nodes {s.nodes} cap {node_cap}")
    chk(s.strings.get("family") == "alphabeta", "family info string missing", f"{s.notes}")
    # The principal variation is a legal line that starts with bestmove.
    if s.pv:
        chk(s.pv[0] == s.bestmove, "pv does not start with bestmove", f"pv {s.pv[:3]} bestmove {s.bestmove}")
        b = board.copy()
        for u in s.pv:
            try:
                mv = chess.Move.from_uci(u)
            except ValueError:
                mv = None
            if mv is None or mv not in b.legal_moves:
                chk(False, "pv is not a legal line", f"pv {s.pv} breaks at {u}")
                break
            b.push(mv)
    else:
        chk(node_cap == 0 or s.depth == 0 or s.book, "no pv although something was searched", s.final)
    if s.score is not None:
        kind, value = s.score
        chk(kind in ("cp", "mate"), "unknown score kind", s.final)
        if kind == "cp":
            chk(abs(value) < 29871, "centipawn score inside the mate range", s.final)
    else:
        chk(False, "final info line without a score", s.final)
    # The personality choice as the interface document describes it.
    eff = effective(profile)
    style = s.strings.get("style")
    if eff["referee"]:
        chk(style is None and "stylenodes" not in s.strings, "referee prints style lines", f"{s.notes}")
    else:
        chk(style in ("best", "pick", "off"), "style info string missing", f"{s.notes}")
        if style in ("best", "pick"):
            chk(s.strings.get("window") == str(eff["window"]), "style window differs from the profile",
                f"window={s.strings.get('window')} expected {eff['window']}")
            try:
                chk(1 <= int(s.strings["depth"]) <= (s.depth or 0),
                    "style depth is not between 1 and the completed depth", f"{s.notes} {s.final}")
                chk(int(s.strings["candidates"]) >= (1 if style == "pick" else 0),
                    "style candidate count is impossible", f"{s.notes}")
            except (KeyError, ValueError):
                chk(False, "style line is incomplete", f"{s.notes}")
        if style == "off":
            chk(s.strings.get("reason") in ("forced", "depth", "score", "mate"), "style=off without a known reason",
                f"{s.notes}")
            if s.strings.get("reason") == "forced":
                chk(len(legal) == 1, "style=off reason=forced with several legal moves", f"{s.notes}")
            if s.strings.get("reason") == "mate":
                chk(s.score is not None and s.score[0] == "mate", "style=off reason=mate without a mate score",
                    f"{s.notes} {s.final}")
            if s.strings.get("reason") == "score":
                chk(s.score is not None and s.score[0] == "cp" and abs(s.score[1]) > 200,
                    "style=off reason=score with a score inside 200 cp", f"{s.notes} {s.final}")
        if style == "pick":
            neutral = all(eff[a] == 0 for a in ("aggression", "materialism", "structure", "trade"))
            chk(not neutral, "a neutral personality picked a candidate", f"{s.notes}")
            try:
                bestcp = int(s.strings["bestcp"])
                window = int(s.strings["window"])
                chk(s.strings["best"] in legal and s.strings["best"] != s.bestmove,
                    "style=pick names a wrong best move", f"{s.notes} bestmove {s.bestmove}")
                chk(s.score is not None and s.score[0] == "cp" and bestcp - window <= s.score[1] <= bestcp,
                    "picked candidate's score is outside the style window", f"{s.notes} {s.final}")
                chk(abs(bestcp) <= 200, "style choice although the best score is beyond 200 cp", f"{s.notes}")
            except (KeyError, ValueError):
                chk(False, "style=pick line is incomplete", f"{s.notes}")
        if not s.book:
            for key in ("qnodes", "stylenodes"):
                if key in s.strings:
                    chk(int(s.strings[key]) <= s.nodes, f"{key} above the node count", f"{s.notes} {s.final}")
    # Intermediate info lines never show more nodes than the final count.
    if not s.book:
        for l in s.lines[: s.final_index]:
            if l.startswith("info depth"):
                t = l.split()
                n = int(t[t.index("nodes") + 1])
                if n > s.nodes:
                    chk(False, "intermediate info line shows more nodes than the final one", l)
                    break
    return ok


def fresh(engine_path, tag="e"):
    e = Engine(engine_path, tag)
    e.send("uci")
    e.read_until(lambda l: l == "uciok", 30)
    return e


# --------------------------------------------------------------------------
# Section: nodes
# --------------------------------------------------------------------------


def section_nodes(rep, args):
    rng = random.Random(args.seed + 1)
    positions = random_positions(rng, 36) + [(f, []) for f in SPECIAL_FENS + TERMINAL_FENS]
    budgets = [0, 1, 2, 3, 7, 20, 64, 150, 333, 1000, 1024, 1025, 2500, 6000]
    profiles = [rand_profile(rng) for _ in range(args.profiles)]
    profiles += [rand_profile(rng, referee=True) for _ in range(3)]
    profiles.append({"family": "alphabeta"})
    profiles.append({"family": "alphabeta", "abilities": {a: 1 for a in ABILITIES}})
    profiles.append({"family": "alphabeta", "abilities": {a: 20 for a in ABILITIES}})
    for lvl in (1, 2, 3):
        profiles.append({"family": "alphabeta", "abilities": {"opening": 1},
                         "talent": {"stage": 0, "pack_level": lvl}})
        profiles.append({"family": "alphabeta", "referee": True, "talent": {"pack_level": lvl}})
    e = fresh(args.engine, "nodes")
    short = 0
    try:
        for pi, profile in enumerate(profiles):
            base = rng.choice([100, 200, 500, 1000])
            seed = rng.randrange(2**64)
            notes = e.configure(profile=profile, seed=seed, base_budget=base, node_clock=False)
            rep.check(not notes, "valid profile produced a note", f"{notes} :: {json.dumps(profile)}")
            for pos in rng.sample(positions, 9):
                for n in rng.sample(budgets, 4):
                    if rng.random() < 0.5:
                        e.send("ucinewgame")
                    go = f"nodes {n}"
                    s = e.search(pos, go)
                    where = lambda: repro(profile, pos, go, seed, base, False)
                    check_search(rep, s, pos, profile, n, where, base=base)
                    if s.nodes is not None and not s.book and board_of(pos).legal_moves.count():
                        # The budget is used in full unless the tree ended.
                        full = s.nodes == n or s.strings.get("stop") == "depth"
                        if not full:
                            short += 1
                        rep.check(full, "go nodes N stopped early without stop=depth",
                                  lambda: f"nodes {s.nodes} of {n}, stop={s.strings.get('stop')} :: {where()}")
            if pi % 10 == 9:
                print(f"  nodes: {pi + 1}/{len(profiles)} profiles", flush=True)
    finally:
        e.close()


# --------------------------------------------------------------------------
# Section: clock
# --------------------------------------------------------------------------


def section_clock(rep, args):
    rng = random.Random(args.seed + 2)
    positions = random_positions(rng, 36) + [(f, []) for f in SPECIAL_FENS]
    remainings = [0, 1, 2, 5, 14, 15, 16, 29, 30, 31, 44, 45, 46, 60, 100, 333, 1000, 5000, 30000, 90000]
    incs = [0, 0, 1, 7, 50, 250, 1000]
    profiles = [rand_profile(rng) for _ in range(args.profiles)]
    profiles += [rand_profile(rng, referee=True) for _ in range(2)]
    for habit in (-200, -1, 0, 1, 200):
        profiles.append({"family": "alphabeta", "abilities": {"opening": 1},
                         "personality": {"budget_habit": habit}})
    profiles.append({"family": "alphabeta", "personality": {"budget_habit": 200},
                     "talent": {"stage": 2, "pack_level": 2, "flaw": "budget_binge"}})
    e = fresh(args.engine, "clock")
    try:
        for pi, profile in enumerate(profiles):
            base = rng.choice([100, 200, 500])
            seed = rng.randrange(2**64)
            e.configure(profile=profile, seed=seed, base_budget=base, node_clock=True)
            eff = effective(profile)
            for pos in rng.sample(positions, 9):
                board = board_of(pos)
                white = board.turn == chess.WHITE
                for _ in range(4):
                    rem = rng.choice(remainings)
                    inc = rng.choice(incs)
                    other_rem = rng.choice(remainings)
                    other_inc = rng.choice(incs)
                    w, wi, b, bi = (rem, inc, other_rem, other_inc) if white else (other_rem, other_inc, rem, inc)
                    go = f"wtime {w} btime {b} winc {wi} binc {bi}"
                    if rng.random() < 0.6:
                        e.send("ucinewgame")
                    s = e.search(pos, go)
                    cap = allowance(rem, inc, eff["budget_habit"])
                    where = lambda: repro(profile, pos, go, seed, base, True, f"(allowance {cap})")
                    check_search(rep, s, pos, profile, cap, where, base=base)
                    if s.nodes is None or s.book:
                        continue
                    rep.check(s.nodes <= rem, "node count above the remaining budget",
                              lambda: f"nodes {s.nodes} remaining {rem} :: {where()}")
                    n_legal = board.legal_moves.count()
                    if n_legal == 1 and not eff["referee"]:
                        hard = max(cap // 4, min(cap, 1))
                        rep.check(s.nodes <= hard, "single reply used more than a quarter of the allowance",
                                  lambda: f"nodes {s.nodes} cap {hard} :: {where()}")
                    elif n_legal > 1:
                        full = s.nodes == cap or s.strings.get("stop") == "depth"
                        rep.check(full, "clocked move did not use its allowance and did not say stop=depth",
                                  lambda: f"nodes {s.nodes} allowance {cap} stop={s.strings.get('stop')} :: {where()}")
            if pi % 10 == 9:
                print(f"  clock: {pi + 1}/{len(profiles)} profiles", flush=True)
        # A go without the mover's clock under NodeClock: answer at once.
        e.configure(profile={"family": "alphabeta", "abilities": {"opening": 1}}, node_clock=True)
        s = e.search((None, []), "btime 5000 binc 100")
        rep.check(s.nodes == 0 and s.bestmove in [m.uci() for m in chess.Board().legal_moves],
                  "go without the mover's clock under NodeClock", f"{s.lines}")
    finally:
        e.close()


# --------------------------------------------------------------------------
# Section: repeat (determinism)
# --------------------------------------------------------------------------


def game_line(rng, plies):
    """A random line from the start position as a list of UCI moves."""
    board = chess.Board()
    moves = []
    for _ in range(plies):
        legal = list(board.legal_moves)
        if not legal or board.is_game_over():
            break
        m = rng.choice(legal)
        board.push(m)
        moves.append(m.uci())
    return moves


def clocked_script(rng, line, start, count, base, mult=1):
    """`count` own moves along `line` from ply `start` (every second ply)
    with a plausible sequence of clocks. Returns [(pos, go)]."""
    rem = 30 * base * mult
    inc = base * mult // 2
    out = []
    for k in range(count):
        ply = start + 2 * k
        if ply > len(line):
            break
        pos = (None, line[:ply])
        if board_of(pos).is_game_over():
            break
        out.append((pos, f"wtime {rem} btime {rem} winc {inc} binc {inc}"))
        rem = max(0, rem - rng.randrange(0, max(2, rem // 6)))
    return out


def run_script(e, script):
    return [e.search(pos, go) for pos, go in script]


def same(a, b):
    return [s.norm for s in a] == [s.norm for s in b]


def first_diff(a, b):
    for i, (x, y) in enumerate(zip(a, b)):
        if x.norm != y.norm:
            for lx, ly in zip(x.norm, y.norm):
                if lx != ly:
                    return f"search #{i}: {lx!r} v {ly!r}"
            return f"search #{i}: different number of lines"
    return "different number of searches"


def section_repeat(rep, args):
    rng = random.Random(args.seed + 3)
    cases = args.profiles
    for ci in range(cases):
        profile = rand_profile(rng)
        if ci % 6 == 5:
            profile = rand_profile(rng, referee=True)
        base = rng.choice([100, 300, 800])
        seed = rng.randrange(2**64)
        clock = rng.random() < 0.7
        line = game_line(rng, 60)
        start = rng.choice([0, 1, 6, 7, 14, 15, 20])
        if clock:
            script = clocked_script(rng, line, start, 7, base, rng.choice([1, 1, 2, 4]))
        else:
            script = [((None, line[: start + 2 * k]), f"nodes {rng.choice([50, 400, 1500, 3000])}")
                      for k in range(7) if start + 2 * k <= len(line)]
        if not script:
            continue
        opts = dict(profile=profile, seed=seed, base_budget=base, node_clock=clock)
        where = lambda: (f"BaseBudget={base} NodeClock={clock} Seed={seed} Profile={json.dumps(profile)} | "
                         + " ; ".join(f"position {pos_text(p)} go {g}" for p, g in script))
        a = fresh(args.engine, "rep-a")
        b = fresh(args.engine, "rep-b")
        c = fresh(args.engine, "rep-c")
        try:
            a.configure(**opts)
            t1 = run_script(a, script)
            for s, (pos, go) in zip(t1, script):
                rep.check(not [n for n in s.notes if "internal error" in n], "internal error",
                          lambda: f"{s.notes} :: {where()}")
            b.configure(**opts)
            t2 = run_script(b, script)
            rep.check(same(t1, t2), "two fresh processes differ", lambda: f"{first_diff(t1, t2)} :: {where()}")
            # The same process again after ucinewgame.
            b.send("ucinewgame")
            t3 = run_script(b, script)
            rep.check(same(t1, t3), "replay after ucinewgame differs from a fresh process",
                      lambda: f"{first_diff(t1, t3)} :: {where()}")
            # A process that did unrelated work first (other profile, other
            # options, other positions, an interrupted game).
            other = rand_profile(rng)
            c.configure(profile=other, seed=rng.randrange(2**64), base_budget=rng.choice([100, 1000]),
                        node_clock=not clock, hash_mb=rng.choice([1, 4]), draw_score=rng.choice([-50, 0, 80]))
            for pos in random_positions(rng, 3):
                c.search(pos, rng.choice(["nodes 700", "wtime 9000 btime 9000 winc 10 binc 10", "depth 3"]))
            c.configure(hash_mb=16, draw_score=0, **opts)
            t4 = run_script(c, script)
            rep.check(same(t1, t4), "process with unrelated earlier work differs from a fresh process",
                      lambda: f"{first_diff(t1, t4)} :: {where()}")
            # Setting the options in another order must not matter.
            c.configure(profile=other, seed=1, base_budget=100, node_clock=False)
            c.setopt("Profile", json.dumps(profile))
            c.setopt("Seed", seed)
            c.setopt("NodeClock", "true" if clock else "false")
            c.setopt("BaseBudget", base)
            c.ready()
            t5 = run_script(c, script)
            rep.check(same(t1, t5), "option order changes the result (no ucinewgame after setoption)",
                      lambda: f"{first_diff(t1, t5)} :: {where()}")
        finally:
            a.close()
            b.close()
            c.close()
        if ci % 10 == 9:
            print(f"  repeat: {ci + 1}/{cases} cases", flush=True)


# --------------------------------------------------------------------------
# Section: referee
# --------------------------------------------------------------------------


def section_referee(rep, args):
    rng = random.Random(args.seed + 4)
    positions = random_positions(rng, 28) + [(f, []) for f in SPECIAL_FENS[:12]]
    for pack in (0, 1, 2, 3):
        base = rng.choice([200, 600])
        plain = {"family": "alphabeta", "referee": True, "abilities": {a: 20 for a in ABILITIES},
                 "talent": {"pack_level": pack}}
        # The same referee with everything that must be ignored.
        noisy = {"family": "alphabeta", "referee": True,
                 "abilities": {a: rng.randint(1, 20) for a in ABILITIES},
                 "personality": {a: rng.choice([-200, 200, 77]) for a in AXES},
                 "talent": {"stage": rng.randint(0, 3), "pack_level": pack, "flaw": rng.choice(FLAWS),
                            "style_window_cp": 45},
                 "eval_weights": {"mobility": 2000, "material": 900}}
        tasks = [(pos, f"nodes {rng.choice([1, 40, 300, 1200, 4000])}") for pos in positions]
        ref = fresh(args.engine, "ref-a")
        try:
            ref.configure(profile=plain, seed=0, base_budget=base, node_clock=False, newgame=True)
            expected = {}
            for i, (pos, go) in enumerate(tasks):
                # One fresh process per answer would be the purest reference;
                # ucinewgame gives the same guarantee and is checked against
                # truly fresh processes below for a sample.
                ref.send("ucinewgame")
                s = ref.search(pos, go)
                expected[i] = s
                n = int(go.split()[1])
                where = lambda: repro(plain, pos, go, 0, base, False)
                check_search(rep, s, pos, plain, n, where, expect_book=False, base=base)
                rep.check("style" not in s.strings and "stylenodes" not in s.strings,
                          "referee prints style lines", lambda: f"{s.notes} :: {where()}")
            for i in rng.sample(range(len(tasks)), 6):
                f = fresh(args.engine, "ref-f")
                try:
                    f.configure(profile=plain, seed=0, base_budget=base, node_clock=False)
                    s = f.search(*tasks[i])
                    rep.check(s.norm == expected[i].norm, "referee: fresh process differs from ucinewgame",
                              lambda: repro(plain, tasks[i][0], tasks[i][1], 0, base, False))
                finally:
                    f.close()
            # Other processes: shuffled order, no ucinewgame in between,
            # other seeds, DrawScore and ignored profile members.
            variants = [
                ("after other searches (no ucinewgame)", plain, 0, 0, False),
                ("other Seed", plain, rng.randrange(1, 2**64), 0, False),
                ("other DrawScore", plain, 0, rng.choice([-300, 250]), False),
                ("ignored profile members", noisy, rng.randrange(2**64), -40, False),
                ("NodeClock on", plain, 5, 0, True),
            ]
            for label, profile, seed, draw, clock in variants:
                o = fresh(args.engine, "ref-o")
                try:
                    o.configure(profile=profile, seed=seed, base_budget=base, node_clock=clock, draw_score=draw)
                    order = list(range(len(tasks)))
                    rng.shuffle(order)
                    for i in order:
                        pos, go = tasks[i]
                        s = o.search(pos, go)
                        rep.check(
                            s.norm == expected[i].norm, f"referee answer depends on: {label}",
                            lambda: (f"got {s.norm[-2:]} expected {expected[i].norm[-2:]} :: "
                                     f"{repro(profile, pos, go, seed, base, clock, f'DrawScore={draw}')}"),
                        )
                finally:
                    o.close()
        finally:
            ref.close()
        print(f"  referee: pack level {pack} done", flush=True)


# --------------------------------------------------------------------------
# Section: seed
# --------------------------------------------------------------------------


def section_seed(rep, args):
    rng = random.Random(args.seed + 5)
    line_positions = [(None, game_line(rng, rng.choice([16, 17, 24, 31, 40]))) for _ in range(10)]
    quiet_cases = 0
    noisy_cases = 0
    noisy_same = 0
    for ci in range(args.profiles):
        kind = ci % 4
        if kind == 0:
            profile = rand_profile(rng, talent=False, noise=False)
        elif kind == 1:
            flaw = rng.choice(["none", "endgame", "budget_binge"])
            profile = rand_profile(rng, talent={"stage": rng.randint(1, 3), "pack_level": rng.randint(0, 3),
                                                "flaw": flaw})
        elif kind == 2:
            profile = rand_profile(rng, talent=False, noise=True)
            profile["abilities"]["opening"] = 1
        else:
            # focus 20 but a weak mental: the seed matters only under
            # pressure, which fixed-node searches of a new game never are.
            profile = rand_profile(rng, talent=False, noise=False)
            profile["abilities"]["mental"] = rng.randint(1, 10)
        base = rng.choice([200, 500])
        script = [(pos, f"nodes {rng.choice([300, 1500, 4000])}") for pos in rng.sample(line_positions, 5)]
        seeds = [rng.randrange(2**64) for _ in range(3)] + [0, 2**64 - 1]
        outs = []
        for seed in seeds:
            e = fresh(args.engine, "seed")
            try:
                e.configure(profile=profile, seed=seed, base_budget=base, node_clock=False)
                out = []
                for pos, go in script:
                    e.send("ucinewgame")
                    out.append(e.search(pos, go))
                outs.append(out)
            finally:
                e.close()
        expect_noise = noise_possible(profile, clocked=False)
        where = lambda: (f"BaseBudget={base} seeds={seeds} Profile={json.dumps(profile)} | "
                         + " ; ".join(f"position {pos_text(p)} go {g}" for p, g in script))
        if not expect_noise:
            quiet_cases += 1
            for out in outs[1:]:
                rep.check(same(outs[0], out), "seed changes the play of a player without noise",
                          lambda: f"{first_diff(outs[0], out)} :: {where()}")
        else:
            noisy_cases += 1
            if all(same(outs[0], out) for out in outs[1:]):
                noisy_same += 1
                rep.check(effective(profile)["focus"] >= 18, "seed has no effect although noise is on",
                          where)
    print(f"  seed: {quiet_cases} noise-free profiles, {noisy_cases} noisy profiles "
          f"({noisy_same} of them unaffected by the seed)", flush=True)
    # Seed parsing: junk must be refused and must not change the seed.
    e = fresh(args.engine, "seed-parse")
    try:
        profile = {"family": "alphabeta", "abilities": {"focus": 1, "opening": 1}}
        pos = line_positions[0]
        e.configure(profile=profile, seed=12345, base_budget=300, node_clock=False)
        ref = e.search(pos, "nodes 2000")
        for junk in ["-1", "18446744073709551616", "abc", "1.5", "0x10", "", " ", "1 2", "+5"]:
            e.send(f"setoption name Seed value {junk}")
            notes = e.ready()
            e.send("ucinewgame")
            s = e.search(pos, "nodes 2000")
            rep.check(s.norm == ref.norm and any("Seed" in n for n in notes),
                      "junk Seed value was accepted or changed the play", f"Seed value {junk!r}: {notes}")
    finally:
        e.close()


# --------------------------------------------------------------------------
# Section: talent
# --------------------------------------------------------------------------


def section_talent(rep, args):
    rng = random.Random(args.seed + 6)
    for ci in range(args.profiles):
        plain = rand_profile(rng, talent=False)
        base = rng.choice([200, 500])
        seed = rng.randrange(2**64)
        line = game_line(rng, 50)
        script = clocked_script(rng, line, rng.choice([0, 1, 12, 13]), 8, base)
        blocks = [
            {"stage": 0},
            {},
            {"stage": 0, "pack_level": 0},
            {"stage": 0, "pack_level": 0, "flaw": rng.choice(FLAWS)},
            {"stage": 0, "pack_level": 0, "flaw": rng.choice(FLAWS[1:]), "style_window_cp": 20},
        ]
        ref = fresh(args.engine, "talent-ref")
        try:
            ref.configure(profile=plain, seed=seed, base_budget=base, node_clock=True)
            t0 = run_script(ref, script)
        finally:
            ref.close()
        for block in rng.sample(blocks, 3):
            p = dict(plain)
            p["talent"] = block
            e = fresh(args.engine, "talent")
            try:
                notes = e.configure(profile=p, seed=seed, base_budget=base, node_clock=True)
                t1 = run_script(e, script)
                rep.check(not notes, "stage-0 talent block produced a note", f"{notes} {block}")
                rep.check(
                    same(t0, t1), "stage-0 talent block changes the play",
                    lambda: (f"{first_diff(t0, t1)} :: BaseBudget={base} NodeClock=true Seed={seed} "
                             f"Profile={json.dumps(p)} v the same without \"talent\" | "
                             + " ; ".join(f"position {pos_text(q)} go {g}" for q, g in script)),
                )
            finally:
                e.close()
    # Contract item 5: an awakened talent plays like the ordinary player with
    # every ability at 20 (except for its flaw), the same pack level and the
    # same style window.
    for ci in range(args.profiles):
        stage = rng.randint(1, 3)
        pack = rng.randint(0, 3)
        flaw = rng.choice(["none", "endgame", "budget_binge"])
        talent = {"stage": stage, "pack_level": pack, "flaw": flaw}
        if rng.random() < 0.5:
            talent["style_window_cp"] = rng.randint(20, 50)
        awake = rand_profile(rng, talent=talent)
        twin = json.loads(json.dumps(awake))
        twin["abilities"] = {a: 20 for a in ABILITIES}
        twin["talent"] = {"stage": 0, "pack_level": pack,
                          "style_window_cp": talent.get("style_window_cp", STYLE_WINDOW_BY_STAGE[stage])}
        if flaw == "endgame":
            twin["abilities"]["endgame"] = 3
        elif flaw == "budget_binge":
            twin.setdefault("personality", {})["budget_habit"] = -200
        base = rng.choice([200, 500])
        seed = rng.randrange(2**64)
        script = clocked_script(rng, game_line(rng, 50), rng.choice([0, 1, 12, 13]), 8, base)
        outs = []
        for p in (awake, twin):
            e = fresh(args.engine, "twin")
            try:
                e.configure(profile=p, seed=seed, base_budget=base, node_clock=True)
                outs.append(run_script(e, script))
            finally:
                e.close()
        rep.check(same(outs[0], outs[1]), "awakened talent does not play like its all-20 twin",
                  lambda: (f"{first_diff(outs[0], outs[1])} :: BaseBudget={base} NodeClock=true Seed={seed} "
                           f"Profile={json.dumps(awake)} v Profile={json.dumps(twin)} | "
                           + " ; ".join(f"position {pos_text(q)} go {g}" for q, g in script)))
    # Members the engine must not read: calc, diligence, name, unknown keys.
    for ci in range(args.profiles):
        plain = rand_profile(rng)
        other = json.loads(json.dumps(plain))
        other["abilities"]["calc"] = rng.randint(1, 20)
        other["abilities"]["diligence"] = rng.randint(1, 20)
        other["name"] = "someone else"
        other["unknown"] = {"x": [1, 2, {"y": None}]}
        other["abilities"]["speed"] = 3
        base = rng.choice([200, 500])
        seed = rng.randrange(2**64)
        script = clocked_script(rng, game_line(rng, 50), rng.choice([0, 1, 12, 13]), 8, base)
        outs = []
        for p in (plain, other):
            e = fresh(args.engine, "inert")
            try:
                notes = e.configure(profile=p, seed=seed, base_budget=base, node_clock=True)
                rep.check(not notes, "unknown keys produce notes", f"{notes}")
                outs.append(run_script(e, script))
            finally:
                e.close()
        rep.check(same(outs[0], outs[1]), "calc, diligence, name or unknown keys change the play",
                  lambda: (f"{first_diff(outs[0], outs[1])} :: BaseBudget={base} NodeClock=true Seed={seed} "
                           f"Profile={json.dumps(plain)} v Profile={json.dumps(other)}"))
    # Missing members mean the documented defaults (abilities 10, axes 0,
    # no talent, referee false, group weights 1000).
    for ci in range(max(4, args.profiles // 4)):
        sparse = rand_profile(rng, talent=rng.choice([False, None]))
        full = json.loads(json.dumps(sparse))
        full["abilities"] = {a: sparse.get("abilities", {}).get(a, 10) for a in ABILITIES}
        full["personality"] = {a: sparse.get("personality", {}).get(a, 0) for a in AXES}
        t = dict(sparse.get("talent") or {})
        full["talent"] = {"stage": t.get("stage", 0), "pack_level": t.get("pack_level", 0),
                          "flaw": t.get("flaw", "none"),
                          "style_window_cp": t.get("style_window_cp", STYLE_WINDOW_BY_STAGE[t.get("stage", 0)])}
        full["referee"] = False
        full["eval_weights"] = {g: sparse.get("eval_weights", {}).get(g, 1000) for g in GROUPS}
        base = rng.choice([200, 500])
        seed = rng.randrange(2**64)
        script = clocked_script(rng, game_line(rng, 50), rng.choice([0, 1, 12, 13]), 8, base)
        outs = []
        for p in (sparse, full):
            e = fresh(args.engine, "defaults")
            try:
                e.configure(profile=p, seed=seed, base_budget=base, node_clock=True)
                outs.append(run_script(e, script))
            finally:
                e.close()
        rep.check(same(outs[0], outs[1]), "a missing profile member does not behave like its documented default",
                  lambda: (f"{first_diff(outs[0], outs[1])} :: BaseBudget={base} NodeClock=true Seed={seed} "
                           f"Profile={json.dumps(sparse)} v Profile={json.dumps(full)}"))
    # Read-only commands between the moves of a game change nothing.
    for ci in range(max(4, args.profiles // 4)):
        profile = rand_profile(rng)
        base = rng.choice([200, 500])
        seed = rng.randrange(2**64)
        script = clocked_script(rng, game_line(rng, 50), rng.choice([0, 1, 12, 13]), 8, base)
        a = fresh(args.engine, "quiet")
        b = fresh(args.engine, "chatty")
        try:
            a.configure(profile=profile, seed=seed, base_budget=base, node_clock=True)
            b.configure(profile=profile, seed=seed, base_budget=base, node_clock=True)
            t1 = run_script(a, script)
            t2 = []
            for pos, go in script:
                b.position(pos)
                for cmd, end in (("legal", "legal"), ("status", "status"), ("fen", "fen"), ("san", "san"),
                                 ("eval", "eval"), ("eval trace", "eval"), ("d", "key"), ("perft 2", "Nodes")):
                    b.send(cmd)
                    b.read_until(lambda l: l.startswith(end), 20)
                b.ready()
                b.send("debug on")
                b.position(pos)
                t2.append(b.go(go))
            rep.check(same(t1, t2), "read-only commands between moves change the play",
                      lambda: f"{first_diff(t1, t2)} :: BaseBudget={base} Seed={seed} Profile={json.dumps(profile)}")
        finally:
            a.close()
            b.close()
    # Out-of-range values: an info string, and the play of the clamped value.
    pairs = [
        ({"abilities": {"vision": 25, "focus": 0, "memory": 99999999999, "opening": -3}},
         {"abilities": {"vision": 20, "focus": 1, "memory": 20, "opening": 1}}, 4),
        ({"personality": {"aggression": 201, "trade": -1000, "budget_habit": 100000}},
         {"personality": {"aggression": 200, "trade": -200, "budget_habit": 200}}, 3),
        ({"talent": {"stage": 9, "pack_level": 7, "style_window_cp": 500}},
         {"talent": {"stage": 3, "pack_level": 3, "style_window_cp": 50}}, 3),
        ({"talent": {"stage": -1, "pack_level": -1, "style_window_cp": 3}},
         {"talent": {"stage": 0, "pack_level": 0, "style_window_cp": 20}}, 3),
        ({"eval_weights": {"mobility": -5, "material": 99999}},
         {"eval_weights": {"mobility": 0, "material": 4000}}, 2),
    ]
    line = game_line(rng, 40)
    script = clocked_script(rng, line, 14, 6, 300)
    for raw, clamped, n_notes in pairs:
        outs = []
        for members in (raw, clamped):
            p = {"family": "alphabeta", "abilities": {"opening": 1}}
            for k, v in members.items():
                p[k] = dict(p.get(k, {}), **v)
            e = fresh(args.engine, "clamp")
            try:
                notes = e.configure(profile=p, seed=99, base_budget=300, node_clock=True)
                outs.append((notes, run_script(e, script)))
            finally:
                e.close()
        rep.check(len([n for n in outs[0][0] if "clamped" in n]) == n_notes and not outs[1][0],
                  "clamped profile values are not announced with an info string",
                  f"{json.dumps(raw)}: notes {outs[0][0]}")
        rep.check(same(outs[0][1], outs[1][1]), "out-of-range value does not play like the clamped value",
                  f"{json.dumps(raw)} v {json.dumps(clamped)}")


# --------------------------------------------------------------------------
# Section: book
# --------------------------------------------------------------------------


def section_book(rep, args):
    rng = random.Random(args.seed + 7)
    lines = [game_line(rng, 30) for _ in range(6)]
    openings = [chess.Board().fen()] + [board_of(p).fen() for p in random_positions(rng, 4, max_plies=20)]
    for ci in range(args.profiles):
        opening = rng.choice([1, 2, 3, 5, 8, 10, 13, 17, 19, 20])
        profile = rand_profile(rng, talent=rng.choice([False, False, None]))
        if "talent" not in profile or profile["talent"].get("stage", 0) == 0:
            profile.setdefault("abilities", {})["opening"] = opening
        eff = effective(profile)
        nbook = book_moves(eff["opening"])
        base = rng.choice([100, 250, 600])
        seed = rng.randrange(2**64)
        clock = rng.random() < 0.6
        # A game start as the runner sends it: opening FEN plus game moves.
        fen = rng.choice(openings)
        board = chess.Board(fen)
        moves = []
        for _ in range(22):
            legal = list(board.legal_moves)
            if not legal or board.is_game_over():
                break
            m = rng.choice(legal)
            board.push(m)
            moves.append(m.uci())
        start = rng.choice([0, 1])
        script = []
        for ply in range(start, len(moves) + 1, 2):
            pos = (fen, moves[:ply])
            if board_of(pos).is_game_over():
                break
            if clock:
                go = f"wtime {20 * base} btime {20 * base} winc {base // 2} binc {base // 2}"
                cap = allowance(20 * base, base // 2, eff["budget_habit"])
            else:
                n = rng.choice([1, 50, 700])
                go = f"nodes {n}"
                cap = n
            script.append((pos, go, cap))
        e = fresh(args.engine, "book")
        try:
            e.configure(profile=profile, seed=seed, base_budget=base, node_clock=clock)
            first = []
            for k, (pos, go, cap) in enumerate(script):
                s = e.search(pos, go)
                first.append(s)
                own_index = len(pos[1]) // 2
                where = lambda: repro(profile, pos, go, seed, base, clock, f"(own move index {own_index}, book moves {nbook})")
                check_search(rep, s, pos, profile, cap, where, expect_book=own_index < nbook, base=base)
                if s.book:
                    rep.check(not [l for l in s.lines if l.startswith("info depth")][:-1],
                              "book move prints intermediate info lines", where)
                    rep.check("tilt" not in s.strings, "book move reports a tilt", where)
        finally:
            e.close()
        # The same book positions must give the same answer with another
        # seed, other abilities (everything but the opening level, which
        # only decides how many moves are book moves) and after unrelated
        # searches without ucinewgame.
        book_items = [(i, item) for i, item in enumerate(script) if first[i].book]
        if not book_items:
            continue
        other = json.loads(json.dumps(profile))
        if not eff["awakened"]:
            for a in ABILITIES:
                if a != "opening":
                    other.setdefault("abilities", {})[a] = rng.randint(1, 20)
        o = fresh(args.engine, "book-o")
        try:
            o.configure(profile=other, seed=rng.randrange(2**64), base_budget=base, node_clock=clock)
            order = list(book_items)
            rng.shuffle(order)
            for i, (pos, go, cap) in order:
                if rng.random() < 0.5:
                    junk = rng.choice(script)
                    o.search(junk[0], junk[1])
                s = o.search(pos, go)
                a, b = first[i], s
                rep.check(
                    a.norm == b.norm, "book move depends on seed, abilities or earlier searches",
                    lambda: (f"{a.norm[-3:]} v {b.norm[-3:]} :: {repro(profile, pos, go, seed, base, clock)} "
                             f"v Profile={json.dumps(other)}"),
                )
        finally:
            o.close()
        if ci % 10 == 9:
            print(f"  book: {ci + 1}/{args.profiles} profiles", flush=True)
    # No book search on an empty budget; the first move after the book is a
    # normal move.
    e = fresh(args.engine, "book-zero")
    try:
        p = {"family": "alphabeta", "abilities": {"opening": 20}}
        e.configure(profile=p, seed=1, base_budget=200, node_clock=True)
        s = e.search((None, []), "wtime 0 btime 0 winc 0 binc 0")
        rep.check(not s.book and s.nodes == 0, "book search on an empty budget", f"{s.lines}")
        s = e.search((None, []), "nodes 0")
        rep.check(not s.book and s.nodes == 0, "book search on go nodes 0", f"{s.lines}")
        s = e.search((None, lines[0][:16]), "wtime 6000 btime 6000 winc 100 binc 100")
        rep.check(not s.book and s.nodes == 300, "move 9 of an opening-20 player is not a normal move",
                  f"{s.lines[-3:]}")
        s = e.search((None, lines[0][:15]), "wtime 6000 btime 6000 winc 100 binc 100")
        rep.check(s.book, "move 8 of an opening-20 player is not a book move", f"{s.lines[-3:]}")
    finally:
        e.close()


# --------------------------------------------------------------------------
# Section: malformed
# --------------------------------------------------------------------------


def deep_json(depth, kind="object"):
    if kind == "object":
        return '{"family":"alphabeta","x":' + '{"a":' * depth + "1" + "}" * depth + "}"
    return '{"family":"alphabeta","x":' + "[" * depth + "]" * depth + "}"


def malformed_values(tmpdir):
    big_keys = "{" + ",".join(f'"k{i}":{i}' for i in range(60000)) + ',"family":"alphabeta"}'
    values = [
        ("empty object", "{}"),
        ("missing family", '{"abilities":{"vision":3}}'),
        ("unknown family", '{"family":"no-such-family"}'),
        ("family number", '{"family":3}'),
        ("family empty", '{"family":""}'),
        ("family null", '{"family":null}'),
        ("family array", '{"family":["alphabeta"]}'),
        ("family very long", '{"family":"' + "a" * 5000 + '"}'),
        ("top-level array", "[1,2,3]"),
        ("top-level number", "42"),
        ("top-level string", '"alphabeta"'),
        ("unterminated", '{"family":"alphabeta"'),
        ("unterminated string", '{"family":"alphabeta'),
        ("trailing comma", '{"family":"alphabeta",}'),
        ("trailing junk", '{"family":"alphabeta"} xyz'),
        ("single quotes", "{'family':'alphabeta'}"),
        ("just a brace", "{"),
        ("wrong types", '{"family":"alphabeta","abilities":{"vision":"high","focus":3.5,"mental":null,'
                        '"memory":[1],"opening":1e1,"calc":true,"endgame":{},"positional":"20"},'
                        '"personality":7,"talent":{"stage":"2","flaw":"lazy","pack_level":{}},'
                        '"referee":"yes","eval_weights":[]}'),
        ("blocks of wrong type", '{"family":"alphabeta","abilities":[],"personality":"x","talent":3,'
                                 '"referee":1,"eval_weights":null,"name":{}}'),
        ("huge numbers", '{"family":"alphabeta","abilities":{"vision":99999999999999999999999999999,'
                         '"focus":-99999999999999999999999999999,"mental":9223372036854775807,'
                         '"memory":-9223372036854775808,"opening":1e999,"endgame":18446744073709551616},'
                         '"personality":{"aggression":9223372036854775807,"contempt":-9223372036854775808,'
                         '"budget_habit":1e308},"talent":{"stage":4294967296,"pack_level":65536,'
                         '"style_window_cp":2147483648},"eval_weights":{"material":9223372036854775807}}'),
        ("number formats", '{"family":"alphabeta","abilities":{"vision":007,"focus":+5,"mental":0x10,'
                           '"memory":5.0,"opening":-0}}'),
        ("negative zero and exponents", '{"family":"alphabeta","abilities":{"vision":-0,"focus":2e1,'
                                        '"mental":1E0},"talent":{"stage":1.0}}'),
        ("duplicate keys", '{"family":"baseline","family":"alphabeta","abilities":{"vision":1},'
                           '"abilities":{"vision":20},"talent":{"stage":3},"talent":{"stage":0}}'),
        ("unicode", '{"family":"alphabeta","name":"\\u0000\\ud83d\\ude00 선수 \\ud800","abilities":{"vision":5}}'),
        ("raw utf-8 name", '{"family":"alphabeta","name":"선수 ♞ 😀"}'),
        ("bad escape", '{"family":"alphabeta","name":"\\x41\\u12"}'),
        ("deep object 60", deep_json(60)),
        ("deep object 70", deep_json(70)),
        ("deep object 5000", deep_json(5000)),
        ("deep array 5000", deep_json(5000, "array")),
        ("deep array 400000", deep_json(400000, "array")),
        ("deep object 150000", deep_json(150000)),
        ("unclosed deep array", '{"family":"alphabeta","x":' + "[" * 500000),
        ("60000 keys", big_keys),
        ("900 kB string", '{"family":"alphabeta","name":"' + "x" * 900000 + '"}'),
        ("line above 1 MiB", '{"family":"alphabeta","name":"' + "y" * 1100000 + '"}'),
        ("many notes", '{"family":"alphabeta","abilities":{' + ",".join(f'"vision":{100 + i}' for i in range(3000)) + "}}"),
        ("flaw variants", '{"family":"alphabeta","talent":{"stage":2,"flaw":"GLASS_MENTAL"}}'),
        ("flaw number", '{"family":"alphabeta","talent":{"stage":2,"flaw":5}}'),
        ("referee and talent", '{"family":"alphabeta","referee":true,"talent":{"stage":3,"pack_level":3,'
                               '"flaw":"budget_binge"}}'),
        ("unknown eval group", '{"family":"alphabeta","eval_weights":{"nope":5,"material":0,"tempo":0,'
                               '"piece_square":0,"mobility":0}}'),
        ("all weights zero", '{"family":"alphabeta","eval_weights":{' + ",".join(f'"{g}":0' for g in GROUPS) + "}}"),
        ("all weights max", '{"family":"alphabeta","eval_weights":{' + ",".join(f'"{g}":4000' for g in GROUPS) + "}}"),
        ("path missing", os.path.join(tmpdir, "no", "such", "profile.json")),
        ("path is a directory", tmpdir),
        ("relative missing path", "no-such-profile.json"),
        ("path with spaces", os.path.join(tmpdir, "with space.json")),
        ("path of a broken file", os.path.join(tmpdir, "broken.json")),
        ("path of a binary file", os.path.join(tmpdir, "binary.json")),
        ("path of a huge file", os.path.join(tmpdir, "huge.json")),
        ("path of an empty file", os.path.join(tmpdir, "empty.json")),
        ("path of a valid file", os.path.join(tmpdir, "valid.json")),
        ("path of a deep file", os.path.join(tmpdir, "deep.json")),
        ("empty value", ""),
        ("<empty>", "<empty>"),
        ("spaces", "    "),
        ("word", "alphabeta"),
    ]
    if os.name != "nt":
        values += [("/dev/null", "/dev/null"), ("/dev/zero", "/dev/zero"), ("/proc/self/mem", "/proc/self/mem"),
                   ("/proc/self/environ", "/proc/self/environ"), ("fifo", os.path.join(tmpdir, "fifo"))]
    return values


def section_malformed(rep, args):
    pos = (None, "e2e4 e7e5 g1f3 b8c6 f1c4 f8c5 c2c3 g8f6 d2d3 d7d6 e1g1 e8g8 b1d2 a7a6 c4b3 c5a7".split())
    legal = [m.uci() for m in board_of(pos).legal_moves]
    with tempfile.TemporaryDirectory() as tmpdir:
        with open(os.path.join(tmpdir, "with space.json"), "w") as f:
            f.write('{"family":"alphabeta","abilities":{"vision":3}}')
        with open(os.path.join(tmpdir, "broken.json"), "w") as f:
            f.write('{"family":"alphabeta",')
        with open(os.path.join(tmpdir, "binary.json"), "wb") as f:
            f.write(bytes(range(256)) * 50)
        with open(os.path.join(tmpdir, "huge.json"), "wb") as f:
            f.write(b'{"family":"alphabeta","name":"' + b"z" * (3 << 20) + b'"}')
        with open(os.path.join(tmpdir, "empty.json"), "w") as f:
            pass
        with open(os.path.join(tmpdir, "valid.json"), "w") as f:
            f.write('﻿{"family":"alphabeta","abilities":{"opening":1}}')
        with open(os.path.join(tmpdir, "deep.json"), "w") as f:
            f.write(deep_json(200000, "array"))
        if os.name != "nt":
            try:
                os.mkfifo(os.path.join(tmpdir, "fifo"))
            except OSError:
                pass
        values = malformed_values(tmpdir)
        e = fresh(args.engine, "malformed")
        try:
            e.configure(profile={"family": "alphabeta", "abilities": {"opening": 1}}, seed=5, base_budget=300,
                        node_clock=False)
            for label, value in values:
                try:
                    if label == "fifo" and not os.path.exists(value):
                        continue
                    e.send(f"setoption name Profile value {value}")
                    notes = e.ready(timeout=30)
                    s = e.search(pos, "nodes 400", timeout=60)
                    internal = [n for n in notes + s.lines if "internal error" in n]
                    rep.check(not internal, "internal error after a malformed profile", f"{label}: {internal}")
                    rep.check(s.bestmove in legal, "no legal move after a malformed profile",
                              f"{label}: bestmove {s.bestmove}")
                    rep.check(s.nodes is not None and s.nodes <= 400, "node cap broken after a malformed profile",
                              f"{label}: nodes {s.nodes}")
                    e.send("eval")
                    e.read_until(lambda l: l.startswith("eval") or "internal error" in l, 20)
                except EngineProblem as ex:
                    rep.fail("engine died or hung on a malformed profile", f"{label}: {ex}")
                    e.close()
                    e = fresh(args.engine, "malformed")
                    e.configure(profile={"family": "alphabeta", "abilities": {"opening": 1}}, seed=5,
                                base_budget=300, node_clock=False)
                rep.count()
            # Raw bytes: NUL, invalid UTF-8, CR, a BOM, very long junk.
            raws = [
                b'setoption name Profile value {"family":"alphabeta","name":"\x00\x01\x02"}\n',
                b'setoption name Profile value {"family":"alpha\xff\xfebeta"}\n',
                b'setoption name Profile value {"family":"alphabeta","name":"\xc3\x28"}\r\n',
                b'\xef\xbb\xbfsetoption name Profile value {"family":"alphabeta"}\n',
                b"setoption name Profile value \x00\n",
                b"setoption name Profile\n",
                b"setoption name Profile value\n",
                b"setoption name Profile value value value {}\n",
                b'setoption name Profile value {"family":"alphabeta"} value 3\n',
                b"setoption name BaseBudget value 99999999999999999999999999\n",
                b"setoption name BaseBudget value -5\n",
                b"setoption name BaseBudget value 0\n",
                b"setoption name BaseBudget value abc\n",
                b"setoption name BaseBudget value 100\n",
                b"setoption name Hash value 0\n",
                b"setoption name Hash value 1\n",
                b"setoption name DrawScore value -99999999\n",
                b"setoption name DrawScore value 10000\n",
                b"setoption name DrawScore value 0\n",
            ]
            for raw in raws:
                try:
                    e.send_raw(raw)
                    notes = e.ready(timeout=30)
                    s = e.search(pos, "nodes 300", timeout=60)
                    internal = [n for n in notes + s.lines if "internal error" in n]
                    rep.check(not internal and s.bestmove in legal, "raw option line broke the engine",
                              f"{raw[:70]!r}: {internal} bestmove {s.bestmove}")
                except EngineProblem as ex:
                    rep.fail("engine died or hung on a raw option line", f"{raw[:70]!r}: {ex}")
                    e.close()
                    e = fresh(args.engine, "malformed")
            # Extreme option values together with tiny and odd searches.
            e.configure(profile={"family": "alphabeta", "abilities": {"opening": 20, "memory": 20}},
                        seed=2**64 - 1, base_budget=100, node_clock=True, draw_score=10000, hash_mb=1)
            for go in ["wtime 1 btime 1", "wtime -5 btime -5 winc -3 binc -3",
                       "wtime 999999999999999999999 btime 1 winc 999999999999999999999 binc 0 nodes 500",
                       "nodes 200 depth 1", "depth 2", "mate 1", "nodes 99999999999999999999 depth 2",
                       "wtime 3000 btime 3000 movestogo 1", "movetime 50", "nodes -4", "depth 0", "depth -3",
                       "wtime 100 btime 100 winc 100000000000 binc 100000000000"]:
                try:
                    s = e.search(pos, go, timeout=120)
                    internal = [n for n in s.lines if "internal error" in n]
                    rep.check(not internal and s.bestmove in legal, "odd go command broke the engine",
                              f"go {go}: {internal} bestmove {s.bestmove}")
                except EngineProblem as ex:
                    rep.fail("engine died or hung on an odd go command", f"go {go}: {ex}")
                    e.close()
                    e = fresh(args.engine, "malformed")
                    e.configure(profile={"family": "alphabeta"}, base_budget=100, node_clock=True)
            rep.check(e.alive(), "engine process died during the malformed-profile checks", e.stderr_text())
            err = e.stderr_text()
            rep.check(not err.strip(), "engine wrote to stderr", err)
        finally:
            e.close()


# --------------------------------------------------------------------------
# Section: weird positions
# --------------------------------------------------------------------------


def section_weird(rep, args):
    rng = random.Random(args.seed + 8)
    fens = []
    for f in WEIRD_FENS:
        try:
            b = chess.Board(f)
        except ValueError:
            continue
        if b.is_valid() and not b.is_game_over():
            fens.append(f)
    profiles = [
        {"family": "alphabeta", "abilities": {"opening": 1}},
        {"family": "alphabeta", "abilities": {a: 20 for a in ABILITIES}},
        {"family": "alphabeta", "abilities": {a: 1 for a in ABILITIES}},
        {"family": "alphabeta", "abilities": {"opening": 1},
         "eval_weights": {g: 4000 for g in GROUPS}},
        {"family": "alphabeta", "abilities": {"opening": 1, "focus": 1, "mental": 1},
         "eval_weights": {g: 4000 for g in GROUPS},
         "personality": {"aggression": 200, "materialism": 200, "structure": 200, "contempt": 200}},
        {"family": "alphabeta", "abilities": {"opening": 1},
         "personality": {"aggression": -200, "materialism": -200, "structure": -200, "trade": 200,
                         "contempt": -200}},
        {"family": "alphabeta", "talent": {"stage": 3, "pack_level": 3, "style_window_cp": 50},
         "personality": {"aggression": 200, "trade": 200}},
        {"family": "alphabeta", "talent": {"stage": 2, "pack_level": 2, "flaw": "endgame"}},
        {"family": "alphabeta", "talent": {"stage": 1, "pack_level": 1, "flaw": "glass_mental"}},
        {"family": "alphabeta", "referee": True, "talent": {"pack_level": 3}},
        {"family": "alphabeta", "referee": True},
    ]
    e = fresh(args.engine, "weird")
    try:
        for profile in profiles:
            for draw in (0, 10000, -10000):
                e.configure(profile=profile, seed=rng.randrange(2**64), base_budget=200, node_clock=False,
                            draw_score=draw)
                for f in fens:
                    pos = (f, [])
                    for go in ("nodes 3000", "nodes 150"):
                        try:
                            s = e.search(pos, go, timeout=120)
                        except EngineProblem as ex:
                            rep.fail("engine died or hung on an unusual position",
                                     f"{ex} :: {repro(profile, pos, go, None, 200, False, f'DrawScore={draw}')}")
                            e.close()
                            e = fresh(args.engine, "weird")
                            e.configure(profile=profile, base_budget=200, node_clock=False, draw_score=draw)
                            continue
                        where = lambda: repro(profile, pos, go, None, 200, False, f"DrawScore={draw}")
                        check_search(rep, s, pos, profile, int(go.split()[1]), where, base=200)
                    e.send("eval")
                    line = e.read_until(lambda l: l.startswith("eval") or "internal error" in l, 20)[-1]
                    rep.check(line.startswith("eval"), "eval command failed on an unusual position",
                              f"{line} :: {f} Profile={json.dumps(profile)}")
                    e.send("eval trace")
                    out = e.read_until(lambda l: l.startswith("eval") or "internal error" in l, 20)
                    rep.check(out[-1].startswith("eval"), "eval trace failed on an unusual position",
                              f"{out[-1]} :: {f} Profile={json.dumps(profile)}")
    finally:
        e.close()


# --------------------------------------------------------------------------
# Section: selfplay
# --------------------------------------------------------------------------


def make_game(rng, index, openings, bases):
    base = rng.choice(bases)
    players = []
    for _ in range(2):
        profile = rand_profile(rng)
        # Budget multiplier of the runner (calc 0.7..1.4, talent up to 16).
        mult = rng.choice([7, 10, 10, 14, 20, 40, 160]) / 10
        players.append({"profile": profile, "mult": mult})
    if openings and rng.random() < 0.7:
        fen = rng.choice(openings)
    else:
        board = chess.Board()
        for _ in range(rng.choice([0, 2, 4, 6])):
            legal = list(board.legal_moves)
            if not legal:
                break
            board.push(rng.choice(legal))
        fen = chess.Board().fen() if board.is_game_over() else board.fen()
    return {
        "index": index,
        "base": base,
        "seed": rng.randrange(2**63),
        "fen": fen,
        "players": players,
        "draw_scores": [rng.choice([0, 0, 0, -30, 25]), rng.choice([0, 0, 0, -30, 25])],
        "max_plies": rng.choice([200, 300, 400]),
    }


def play_game(rep, engines, game, engine_path):
    """Plays one game. `engines` is a pair of live processes (reused) or
    None (two fresh processes). Returns the record of every move."""
    own = engines is None
    if own:
        engines = [fresh(engine_path, f"g{game['index']}w"), fresh(engine_path, f"g{game['index']}b")]
    record = []
    try:
        board = chess.Board(game["fen"])
        start_turn = board.turn
        state = []
        for side in (0, 1):
            pl = game["players"][side]
            eff = effective(pl["profile"])
            b = int(30 * game["base"] * pl["mult"])
            inc = int(game["base"] * pl["mult"] / 2)
            state.append({"eff": eff, "rem": b, "inc": inc, "base": b, "last": None, "first": True})
            notes = engines[side].configure(profile=pl["profile"], seed=game["seed"], base_budget=game["base"],
                                            node_clock=True, draw_score=game["draw_scores"][side], hash_mb=16)
            rep.check(not notes, "notes while configuring a valid profile", f"{notes}")
        moves = []
        tag = lambda: (f"game {game['index']} (seed {game['seed']}, B {game['base']}, fen {game['fen']}) "
                       f"ply {len(moves)} white={json.dumps(game['players'][0]['profile'])} "
                       f"black={json.dumps(game['players'][1]['profile'])} "
                       f"mult={[p['mult'] for p in game['players']]} moves {' '.join(moves)}")
        result = "ply cap"
        while len(moves) < game["max_plies"]:
            if board.is_game_over(claim_draw=True):
                result = board.result(claim_draw=True)
                break
            side = 0 if board.turn == chess.WHITE else 1
            # Player 0 is always White: with a black-to-move opening FEN
            # Black simply moves first.
            st = state[side]
            eng = engines[side]
            w, b = state[0], state[1]
            go = f"wtime {w['rem']} btime {b['rem']} winc {w['inc']} binc {b['inc']}"
            pos = (game["fen"], list(moves))
            s = eng.search(pos, go, timeout=180)
            cap = allowance(st["rem"], st["inc"], st["eff"]["budget_habit"])
            own_index = len(moves) // 2
            expect_book = own_index < book_moves(st["eff"]["opening"]) and cap != 0
            where = lambda: f"{go} (allowance {cap}) :: {tag()}"
            ok = check_search(rep, s, pos, game["players"][side]["profile"], cap, where,
                              expect_book=expect_book, base=game["base"])
            if s.bestmove is None or chess.Move.from_uci(s.bestmove) not in board.legal_moves:
                result = "illegal move"
                break
            nodes = s.nodes or 0
            rep.check(nodes <= st["rem"], "reported nodes above the remaining budget (loss on budget)",
                      lambda: f"nodes {nodes} remaining {st['rem']} :: {where()}")
            n_legal = board.legal_moves.count()
            if not s.book and ok:
                if n_legal == 1 and not st["eff"]["referee"]:
                    rep.check(nodes <= max(cap // 4, min(cap, 1)), "single reply above a quarter of the allowance",
                              lambda: f"nodes {nodes} :: {where()}")
                else:
                    rep.check(nodes == cap or s.strings.get("stop") == "depth",
                              "move did not use its allowance and did not say stop=depth",
                              lambda: f"nodes {nodes} stop={s.strings.get('stop')} :: {where()}")
                # The mental rule of the interface document, predicted from
                # the outside: previous own score and remaining budget.
                e = st["eff"]
                score_p = st["last"] is not None and st["last"] <= e["tilt"]
                budget_p = st["rem"] * 5 < st["base"]
                want = None
                if e["mental"] < 20 and (score_p or budget_p):
                    want = "score+budget" if score_p and budget_p else ("score" if score_p else "budget")
                rep.check(s.strings.get("tilt") == want, "tilt info string differs from the documented rule",
                          lambda: f"tilt={s.strings.get('tilt')} expected {want} (last own score {st['last']}, "
                                  f"remaining {st['rem']} of base {st['base']}) :: {where()}")
            if s.score is not None:
                kind, value = s.score
                if kind == "cp":
                    st["last"] = value
                else:
                    st["last"] = 30000 if value > 0 else -30000
            record.append((s.bestmove, nodes, s.score, tuple(s.norm)))
            st["rem"] = st["rem"] - nodes + st["inc"]
            board.push_uci(s.bestmove)
            moves.append(s.bestmove)
        for eng in engines:
            err = eng.stderr_text()
            rep.check(not err.strip(), "engine wrote to stderr during a game", lambda: f"{err} :: {tag()}")
        return record, result, len(moves)
    finally:
        if own:
            for eng in engines:
                eng.close()


def section_selfplay(rep, args):
    rng = random.Random(args.seed + 9)
    openings = []
    path = os.path.join(ROOT, "data", "openings-provisional.json")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        items = data.get("openings", data) if isinstance(data, dict) else data
        for item in items:
            fen = item.get("fen") if isinstance(item, dict) else item
            if isinstance(fen, str):
                try:
                    if chess.Board(fen).is_valid():
                        openings.append(fen)
                except ValueError:
                    pass
    except (OSError, ValueError):
        pass
    print(f"  selfplay: {len(openings)} openings from data/openings-provisional.json", flush=True)
    bases = [int(b) for b in args.bases.split(",") if b.strip()]
    games = [make_game(rng, i, openings, bases) for i in range(args.games)]
    replay = set(rng.sample(range(args.games), min(args.replays, args.games)))
    lock = threading.Lock()
    all_engines = []
    stats = {"done": 0, "plies": 0, "results": {}, "replayed": 0, "errors": 0}
    local = threading.local()

    def worker(game):
        # Reused processes: one pair per worker thread, profiles switched
        # with setoption between games.
        if not hasattr(local, "engines") or local.engines is None:
            local.engines = [fresh(args.engine, "sp-w"), fresh(args.engine, "sp-b")]
            with lock:
                all_engines.extend(local.engines)
        try:
            record, result, plies = play_game(rep, local.engines, game, args.engine)
        except EngineProblem as ex:
            rep.fail("engine died or hung during self-play",
                     f"{ex} :: game {game['index']} seed {game['seed']} B {game['base']} fen {game['fen']} "
                     f"white={json.dumps(game['players'][0]['profile'])} "
                     f"black={json.dumps(game['players'][1]['profile'])}")
            for eng in local.engines:
                eng.close()
            local.engines = None
            with lock:
                stats["errors"] += 1
            return
        rep.count()
        if game["index"] in replay:
            try:
                record2, _result2, _plies2 = play_game(rep, None, game, args.engine)
                same_game = record == record2
                if not same_game:
                    k = next((i for i, (x, y) in enumerate(zip(record, record2)) if x != y),
                             min(len(record), len(record2)))
                    a = record[k][:3] if k < len(record) else None
                    b = record2[k][:3] if k < len(record2) else None
                    rep.fail("replay in fresh processes differs from the game in reused processes",
                             f"first difference at ply {k}: {a} v {b} :: game {game['index']} seed {game['seed']} "
                             f"B {game['base']} fen {game['fen']} "
                             f"white={json.dumps(game['players'][0]['profile'])} "
                             f"black={json.dumps(game['players'][1]['profile'])} "
                             f"mult={[p['mult'] for p in game['players']]} "
                             f"moves {' '.join(r[0] for r in record[:k])}")
                rep.count()
                with lock:
                    stats["replayed"] += 1
            except EngineProblem as ex:
                rep.fail("engine died or hung during a replay", f"{ex} :: game {game['index']}")
        with lock:
            stats["done"] += 1
            stats["plies"] += plies
            stats["results"][result] = stats["results"].get(result, 0) + 1
            if stats["done"] % 25 == 0:
                print(f"  selfplay: {stats['done']}/{len(games)} games, {stats['plies']} plies, "
                      f"{stats['replayed']} replays, results {stats['results']}", flush=True)

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        list(pool.map(worker, games))
    for eng in all_engines:
        eng.close()
    print(f"  selfplay: {stats['done']} games finished, {stats['plies']} plies, {stats['replayed']} replayed, "
          f"{stats['errors']} aborted, results {stats['results']}", flush=True)
    rep.check(stats["errors"] == 0 and stats["done"] == len(games), "not every self-play game finished",
              f"{stats}")


# --------------------------------------------------------------------------
# Section: deep (league-size budgets)
# --------------------------------------------------------------------------


def section_deep(rep, args):
    rng = random.Random(args.seed + 10)
    positions = random_positions(rng, 14, max_plies=70) + [(f, []) for f in SPECIAL_FENS[14:21]]
    profiles = []
    for pack in (0, 1, 2, 3):
        profiles.append({"family": "alphabeta", "referee": True, "talent": {"pack_level": pack}})
        profiles.append({"family": "alphabeta", "abilities": {"opening": 1},
                         "personality": {"aggression": rng.choice([-200, 200]), "trade": rng.choice([-200, 200])},
                         "talent": {"stage": max(1, pack), "pack_level": pack, "flaw": rng.choice(FLAWS)}})
        profiles.append({"family": "alphabeta",
                         "abilities": {"opening": 1, "vision": rng.randint(1, 19), "focus": rng.randint(1, 19),
                                       "memory": rng.randint(1, 20), "mental": rng.randint(1, 19)},
                         "talent": {"stage": 0, "pack_level": pack}})
    profiles += [rand_profile(rng) for _ in range(6)]
    base = 20000
    for pi, profile in enumerate(profiles):
        seed = rng.randrange(2**64)
        eff = effective(profile)
        tasks = []
        for pos in rng.sample(positions, 3):
            n = rng.choice([20000, 50000, 120000, 250000])
            tasks.append((pos, f"nodes {n}", n, False))
        for pos in rng.sample(positions, 2):
            rem = rng.choice([600000, 150000, 2400000])
            inc = rng.choice([10000, 0, 40000])
            tasks.append((pos, f"wtime {rem} btime {rem} winc {inc} binc {inc}",
                          allowance(rem, inc, eff["budget_habit"]), True))
        outs = []
        for run in range(2):
            e = fresh(args.engine, "deep")
            try:
                out = []
                for pos, go, cap, clock in tasks:
                    e.configure(profile=profile, seed=seed, base_budget=base, node_clock=clock)
                    s = e.search(pos, go, timeout=300)
                    out.append(s)
                    if run == 0:
                        where = lambda: repro(profile, pos, go, seed, base, clock)
                        check_search(rep, s, pos, profile, cap, where, base=base)
                        if s.nodes is not None and not s.book and board_of(pos).legal_moves.count() > 1:
                            rep.check(s.nodes == cap or s.strings.get("stop") == "depth",
                                      "budget not used in full and no stop=depth",
                                      lambda: f"nodes {s.nodes} of {cap} stop={s.strings.get('stop')} :: {where()}")
                outs.append(out)
            finally:
                e.close()
        rep.check(same(outs[0], outs[1]), "two fresh processes differ at league-size budgets",
                  lambda: f"{first_diff(outs[0], outs[1])} :: BaseBudget={base} Seed={seed} "
                          f"Profile={json.dumps(profile)}")
        print(f"  deep: {pi + 1}/{len(profiles)} profiles", flush=True)


# --------------------------------------------------------------------------
# Section: stop and wall clock (not used by the league, must still be safe)
# --------------------------------------------------------------------------


def section_stop(rep, args):
    rng = random.Random(args.seed + 11)
    positions = random_positions(rng, 10, max_plies=60)
    profiles = [
        {"family": "alphabeta", "abilities": {"opening": 20}},
        {"family": "alphabeta", "abilities": {"opening": 1, "focus": 3, "vision": 4}},
        {"family": "alphabeta", "talent": {"stage": 3, "pack_level": 3}},
        {"family": "alphabeta", "referee": True, "talent": {"pack_level": 2}},
    ] + [rand_profile(rng) for _ in range(4)]
    e = fresh(args.engine, "stop")
    try:
        for profile in profiles:
            for clock in (False, True):
                e.configure(profile=profile, seed=rng.randrange(2**64), base_budget=20000, node_clock=clock)
                for pos in rng.sample(positions, 4):
                    legal = [m.uci() for m in board_of(pos).legal_moves]
                    go = rng.choice(["infinite", "nodes 2000000000", "depth 60", "infinite"])
                    e.position(pos)
                    e.send("go " + go)
                    time.sleep(rng.choice([0.0, 0.01, 0.05, 0.2]))
                    early = []
                    if rng.random() < 0.5:
                        e.send("isready")
                        t0 = time.monotonic()
                        early = e.read_until(lambda l: l == "readyok", 10)[:-1]
                        rep.check(time.monotonic() - t0 < 3.0, "isready during a search took more than 3 s",
                                  repro(profile, pos, go, None, 20000, clock))
                    t0 = time.monotonic()
                    e.send("stop")
                    try:
                        if any(l.startswith("bestmove") for l in early):
                            # The search had ended by itself before isready.
                            s = Search(early)
                        else:
                            s = Search(early + e.read_until(lambda l: l.startswith("bestmove"), 20))
                    except EngineProblem as ex:
                        rep.fail("no bestmove after stop", f"{ex} :: {repro(profile, pos, go, None, 20000, clock)}")
                        e.close()
                        e = fresh(args.engine, "stop")
                        e.configure(profile=profile, base_budget=20000, node_clock=clock)
                        continue
                    took = time.monotonic() - t0
                    where = lambda: repro(profile, pos, go, None, 20000, clock, f"(stop answered after {took:.2f}s)")
                    rep.check(took < 5.0, "stop took more than 5 s", where)
                    rep.check(s.bestmove in legal, "illegal bestmove after stop", where)
                    rep.check(not [n for n in s.notes if "internal error" in n], "internal error after stop",
                              lambda: f"{s.notes} :: {where()}")
                    rep.check(s.final is not None and s.lines[-2] == s.final,
                              "no final info line before bestmove after stop", where)
                    if s.pv:
                        rep.check(s.pv[0] == s.bestmove, "pv does not start with bestmove after stop", where)
        # Wall-clock searches end in time.
        for profile in profiles[:4]:
            e.configure(profile=profile, seed=3, base_budget=20000, node_clock=False)
            for pos in rng.sample(positions, 3):
                legal = [m.uci() for m in board_of(pos).legal_moves]
                for go, limit in (("movetime 100", 0.6), ("wtime 1500 btime 1500 winc 0 binc 0", 0.6),
                                  ("wtime 40 btime 40", 0.5), ("movetime 1", 0.5)):
                    t0 = time.monotonic()
                    s = e.search(pos, go, timeout=30)
                    took = time.monotonic() - t0
                    where = lambda: repro(profile, pos, go, None, 20000, False, f"(took {took:.2f}s)")
                    rep.check(took < limit, "wall-clock search overran its time", where)
                    rep.check(s.bestmove in legal, "illegal bestmove in a wall-clock search", where)
                    rep.check(not [n for n in s.notes if "internal error" in n],
                              "internal error in a wall-clock search", lambda: f"{s.notes} :: {where()}")
        rep.check(not e.stderr_text().strip(), "engine wrote to stderr", e.stderr_text())
    finally:
        e.close()


# --------------------------------------------------------------------------
# Section: fenfuzz (random material on random squares)
# --------------------------------------------------------------------------


def random_fen(rng):
    """A random placement: few-piece endgames, promoted material, odd
    castling and en-passant fields. Not necessarily a legal position; the
    engine decides (and must refuse or cope)."""
    kind = rng.random()
    board = {}
    squares = list(range(64))
    rng.shuffle(squares)

    def put(piece, allowed=None):
        for i, sq in enumerate(squares):
            if allowed is None or allowed(sq):
                board[sq] = piece
                squares.pop(i)
                return

    kings = "Kk"
    if rng.random() < 0.04:
        kings = rng.choice(["K", "k", "KKk", ""])
    for k in kings:
        put(k)
    not_edge = lambda sq: 1 <= sq // 8 <= 6
    any_rank = rng.random() < 0.05
    if kind < 0.45:
        # Endgames: up to five extra men.
        for _ in range(rng.randint(0, 5)):
            piece = rng.choice("PPPPppppNnBbRrQq")
            put(piece, None if piece not in "Pp" or any_rank else not_edge)
    elif kind < 0.7:
        for _ in range(rng.randint(4, 14)):
            piece = rng.choice("PPPPPPppppppNnBbRrQq")
            put(piece, None if piece not in "Pp" or any_rank else not_edge)
    elif kind < 0.85:
        # One kind of piece many times (promotions).
        piece = rng.choice("QqRrBbNnPp")
        other = rng.choice("QqRrBbNnPp")
        for _ in range(rng.randint(3, 15)):
            pc = piece if rng.random() < 0.8 else other
            put(pc, None if pc not in "Pp" or any_rank else not_edge)
    else:
        for _ in range(rng.randint(15, 30)):
            piece = rng.choice("PPPPPPPPppppppppNNnnBBbbRRrrQq")
            put(piece, None if piece not in "Pp" or any_rank else not_edge)
    rows = []
    for rank in range(7, -1, -1):
        row = ""
        empty = 0
        for file in range(8):
            pc = board.get(rank * 8 + file)
            if pc is None:
                empty += 1
            else:
                if empty:
                    row += str(empty)
                    empty = 0
                row += pc
        if empty:
            row += str(empty)
        rows.append(row)
    side = rng.choice("wb")
    castling = "-" if rng.random() < 0.8 else rng.choice(["KQkq", "K", "q", "Kq", "Qk"])
    ep = "-"
    if rng.random() < 0.1:
        ep = rng.choice("abcdefgh") + ("6" if side == "w" else "3")
    half = rng.choice([0, 0, 0, 1, 5, 40, 98, 99, 100, 101, 255, 5000])
    full = rng.choice([1, 1, 30, 200, 9999])
    return f"{'/'.join(rows)} {side} {castling} {ep} {half} {full}"


def section_fenfuzz(rep, args):
    rng = random.Random(args.seed + 13)
    profiles = [
        {"family": "alphabeta", "abilities": {a: 1 for a in ABILITIES}},
        {"family": "alphabeta", "abilities": {"opening": 1, "endgame": 20, "positional": 20, "focus": 6},
         "personality": {"aggression": 200, "materialism": -200, "structure": 200, "trade": 200},
         "eval_weights": {g: rng.choice([0, 1000, 4000]) for g in GROUPS}},
        {"family": "alphabeta", "talent": {"stage": 3, "pack_level": 3, "style_window_cp": 50},
         "personality": {"aggression": -200, "trade": -200, "materialism": 200}},
        {"family": "alphabeta", "referee": True, "talent": {"pack_level": 3}},
        {"family": "alphabeta", "referee": True},
    ]
    engines = []
    try:
        for i, profile in enumerate(profiles):
            e = fresh(args.engine, f"fuzz{i}")
            e.configure(profile=profile, seed=rng.randrange(2**64), base_budget=100, node_clock=False)
            engines.append(e)
        accepted = 0
        valid = 0
        total = args.fens
        for n in range(total):
            fen = random_fen(rng)
            ok = None
            for i, e in enumerate(engines):
                profile = profiles[i]
                where = lambda: f"position fen {fen} | Profile={json.dumps(profile)} BaseBudget=100"
                try:
                    e.send("ucinewgame")
                    e.send("position startpos")
                    e.send(f"position fen {fen}")
                    notes = e.ready(20)
                    if any("invalid fen" in x for x in notes):
                        ok = False
                        break
                    ok = True
                    e.send("legal")
                    legal = e.read_until(lambda l: l.startswith("legal") or "internal error" in l, 20)[-1].split()[1:]
                    for cmd in ("eval", "eval trace"):
                        e.send(cmd)
                        out = e.read_until(lambda l: l.startswith("eval") or "internal error" in l, 20)
                        rep.check(out[-1].startswith("eval"), f"{cmd} fails on an accepted position",
                                  lambda: f"{out[-1]} :: {where()}")
                    for go in ("nodes 250", "nodes 1500" if n % 5 == 0 else "nodes 30"):
                        s = e.go(go, timeout=60)
                        internal = [x for x in s.notes if "internal error" in x]
                        rep.check(not internal, "internal error on an accepted position",
                                  lambda: f"{internal} :: {where()} | go {go}")
                        if legal:
                            rep.check(s.bestmove in legal, "bestmove not among the engine's own legal moves",
                                      lambda: f"bestmove {s.bestmove} :: {where()} | go {go}")
                        else:
                            rep.check(s.bestmove == "0000", "bestmove without a legal move",
                                      lambda: f"bestmove {s.bestmove} :: {where()} | go {go}")
                        cap = int(go.split()[1])
                        rep.check(s.nodes is not None and (s.nodes <= cap or s.book), "node cap broken",
                                  lambda: f"nodes {s.nodes} :: {where()} | go {go}")
                except EngineProblem as ex:
                    rep.fail("engine died or hung on a random position", f"{ex} :: {where()}")
                    e.close()
                    engines[i] = fresh(args.engine, f"fuzz{i}")
                    engines[i].configure(profile=profile, seed=1, base_budget=100, node_clock=False)
            if ok:
                accepted += 1
                try:
                    if chess.Board(fen).is_valid():
                        valid += 1
                except ValueError:
                    pass
            if n % 500 == 499:
                print(f"  fenfuzz: {n + 1}/{total} placements, {accepted} accepted by the engine "
                      f"({valid} valid for python-chess)", flush=True)
        for e in engines:
            rep.check(not e.stderr_text().strip(), "engine wrote to stderr", e.stderr_text())
    finally:
        for e in engines:
            e.close()


# --------------------------------------------------------------------------
# Section: baseline (needs --m1-engine: a binary built from Milestone 1)
# --------------------------------------------------------------------------


def section_baseline(rep, args):
    if not args.m1_engine:
        print("  baseline: skipped (give --m1-engine <binary built from the Milestone 1 commit>)")
        return
    rng = random.Random(args.seed + 12)
    positions = random_positions(rng, 60) + [(f, []) for f in SPECIAL_FENS + TERMINAL_FENS]
    old = fresh(args.m1_engine, "m1")
    new = fresh(args.engine, "m2")
    try:
        for profile in ("", "{}", '{"family":"baseline"}', '{"family":"baseline","name":"x","abilities":{"vision":1},'
                        '"personality":{"aggression":200},"talent":{"stage":3,"pack_level":3}}'):
            for clock in (False, True):
                seed = rng.randrange(2**64)
                draw = rng.choice([0, 0, -25, 40])
                for e in (old, new):
                    e.configure(profile=profile, seed=seed, node_clock=clock, draw_score=draw,
                                hash_mb=rng.choice([16]))
                for pos in rng.sample(positions, 40):
                    if clock:
                        rem = rng.choice([0, 1, 30, 31, 500, 20000, 600000])
                        inc = rng.choice([0, 3, 100, 5000])
                        go = f"wtime {rem} btime {rem} winc {inc} binc {inc}"
                    else:
                        go = rng.choice(["nodes 0", "nodes 1", "nodes 77", "nodes 1500", "nodes 20000",
                                         "nodes 60000", "depth 1", "depth 3", "depth 4"])
                    a = old.search(pos, go)
                    b = new.search(pos, go)
                    rep.check(a.norm == b.norm, "baseline family differs from the Milestone 1 binary",
                              lambda: f"{[x for x, y in zip(a.norm, b.norm) if x != y][:1]} v "
                                      f"{[y for x, y in zip(a.norm, b.norm) if x != y][:1]} :: "
                                      f"{repro(profile, pos, go, seed, None, clock, f'DrawScore={draw}')}")
                    for e in (old, new):
                        e.send("eval")
                    ea = old.read_until(lambda l: l.startswith("eval"), 10)[-1]
                    eb = new.read_until(lambda l: l.startswith("eval"), 10)[-1]
                    rep.check(ea == eb, "baseline eval command differs from the Milestone 1 binary",
                              lambda: f"{ea} v {eb} :: {pos_text(pos)}")
    finally:
        old.close()
        new.close()


# --------------------------------------------------------------------------

SECTIONS = {
    "nodes": section_nodes,
    "clock": section_clock,
    "repeat": section_repeat,
    "referee": section_referee,
    "seed": section_seed,
    "talent": section_talent,
    "book": section_book,
    "malformed": section_malformed,
    "weird": section_weird,
    "fenfuzz": section_fenfuzz,
    "baseline": section_baseline,
    "deep": section_deep,
    "stop": section_stop,
    "selfplay": section_selfplay,
}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--engine", default=DEFAULT_ENGINE)
    ap.add_argument("--m1-engine", default="", help="Milestone 1 binary for the baseline comparison")
    ap.add_argument("--only", default="", help="comma-separated sections (default: all)")
    ap.add_argument("--seed", type=int, default=20261129, help="seed of the test generator")
    ap.add_argument("--profiles", type=int, default=40, help="random profiles (or cases) per section")
    ap.add_argument("--fens", type=int, default=3000, help="random placements of the fenfuzz section")
    ap.add_argument("--games", type=int, default=300, help="self-play games")
    ap.add_argument("--replays", type=int, default=60, help="self-play games replayed in fresh processes")
    ap.add_argument("--bases", default="100,150,200,300,400,600",
                    help="comma-separated BaseBudget values of the self-play games")
    ap.add_argument("--jobs", type=int, default=2, help="concurrent self-play games (one searching process each)")
    args = ap.parse_args()
    if not os.path.isfile(args.engine):
        print(f"engine binary not found: {args.engine} (cargo build --release in engine/)")
        return 2
    with open(args.engine, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()
    print(f"engine {args.engine}\nsha256 {digest}\ngenerator seed {args.seed}")
    names = [n.strip() for n in args.only.split(",") if n.strip()] or list(SECTIONS)
    unknown = [n for n in names if n not in SECTIONS]
    if unknown:
        print(f"unknown section(s): {unknown}; available: {list(SECTIONS)}")
        return 2
    validate_fens()
    rep = Report()
    for name in names:
        rep.section = name
        t0 = time.monotonic()
        print(f"\n== {name} ==", flush=True)
        try:
            SECTIONS[name](rep, args)
        except EngineProblem as ex:
            rep.fail("section aborted: engine died or hung", str(ex))
        rep.check(not SLOW_QUITS, "engine did not exit within 10 s of quit", f"{SLOW_QUITS[:5]}")
        rep.check(not BAD_EXITS, "engine exited with a non-zero code", f"{BAD_EXITS[:5]}")
        del SLOW_QUITS[:], BAD_EXITS[:]
        print(f"   {name}: {time.monotonic() - t0:.1f}s", flush=True)
    return rep.summary()


if __name__ == "__main__":
    sys.exit(main())
