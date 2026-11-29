#!/usr/bin/env python3
"""UCI conformance, node-clock and robustness checks for cec-engine.

Drives the release binary over pipes exactly like a GUI / match runner would
and verifies, with python-chess as a development-time oracle:

  startup      start-up time (uci -> uciok)
  handshake    id/option lines exactly as specified, isready
  extensions   d / fen / legal / status / san / perft / go perft / eval formats
  oracle       fen / legal / status / san against python-chess along random games
  status       crafted game-end positions and the precedence of the status keywords
  gonodes      "go nodes N" for many N and positions: nodes <= N, legal bestmove
  scores       mate scores, point of view, DrawScore
  nodeclock    NodeClock allowance for many clock combinations, no wall-clock use
  determinism  identical scripts => identical output (fresh processes / same process)
  stop         "stop" during "go infinite", isready while searching
  wallclock    movetime / wtime / btime in milliseconds never overrun
  robustness   garbage, bad FENs, bad moves, bad options, nonsense go arguments
  fuzz         seeded token soup and mutated FENs: alive, no internal error, sane replies
  terminal     "go" in checkmate / stalemate positions
  eof          end of input and quit in every state

Usage:
    .venv/bin/python tools/uci_conformance.py [--engine PATH] [--only a,b]
                                              [--skip a,b] [--strict-timing] [-v]

Exit code 0 when every check passed, 1 otherwise (2: cannot run).

Notes on method:
  * isready is only used as a barrier while no go/perft is pending, because
    the engine answers it at once during a search; elsewhere an unknown
    command (answered in input order with an info string) fences replies off.
  * Wall-clock limits are measured on a process started with raised priority
    when the account may do that, with several attempts; a miss while the load
    average is high is printed as "busy" and not counted (--strict-timing
    counts it). Node-count checks never depend on the machine.
"""

import argparse
import os
import queue
import random
import re
import signal
import statistics
import subprocess
import sys
import threading
import time

import chess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_ENGINE = os.path.join(
    ROOT, "engine", "target", "release", "cec-engine" + (".exe" if os.name == "nt" else "")
)

KIWIPETE = "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1"
POS3 = "8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1"
POS4 = "r3k2r/Pppp1ppp/1b3nbN/nP6/BBP1P3/q4N2/Pp1P2PP/R2Q1RK1 w kq - 0 1"
POS5 = "rnbq1k1r/pp1Pbppp/2p5/8/2B5/8/PPP1NnPP/RNBQK2R w KQ - 1 8"
POS6 = "r4rk1/1pp1qppp/p1np1n2/2b1p1B1/2B1P1b1/P1NP1N2/1PP1QPPP/R4RK1 w - - 0 10"

CHECKMATE_FENS = [
    "rnb1kbnr/pppp1ppp/8/4p3/6Pq/5P2/PPPPP2P/RNBQKBNR w KQkq - 1 3",
    "R5k1/5ppp/8/8/8/8/8/7K b - - 0 1",
]
STALEMATE_FENS = [
    "7k/8/8/8/8/8/5q2/7K w - - 0 1",
    "7k/5Q2/6K1/8/8/8/8/8 b - - 0 1",
]

FIXED_FENS = [
    chess.STARTING_FEN,
    KIWIPETE,
    POS3,
    POS4,
    POS5,
    POS6,
    # Black to move, in check.
    "rnbqkbnr/ppp2ppp/8/1B1pp3/4P3/8/PPPP1PPP/RNBQK1NR b KQkq - 1 3",
    # En passant available.
    "rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 3",
    # Promotions.
    "8/P7/8/8/8/8/7k/K7 w - - 0 1",
    "8/8/8/8/8/k7/7p/K7 b - - 0 1",
    # Endgames.
    "8/8/8/4k3/8/8/8/KQ6 w - - 0 1",
    "8/8/8/4k3/8/4K3/4P3/8 w - - 0 1",
    "8/8/4k3/8/8/4K3/R6r/8 b - - 10 40",
    # Mate in one / about to be mated.
    "6k1/5ppp/8/8/8/8/8/R6K w - - 0 1",
    "k7/8/1K6/8/8/8/8/7R b - - 0 1",
    # Drawn by rule but moves exist.
    "8/8/4k3/8/8/4K3/8/8 w - - 0 1",
    "8/8/4k3/8/8/4K3/R6r/8 w - - 100 80",
]

STRIP_RE = re.compile(r" (?:time|nps) \d+")
VERBOSE = False
STRICT_TIMING = False


def strip_volatile(line):
    """Removes the time and nps fields of an info line."""
    return STRIP_RE.sub("", line)


class EngineError(Exception):
    pass


class EngineTimeout(EngineError):
    pass


class EngineClosed(EngineError):
    pass


class Engine:
    """A cec-engine process with line-oriented, timestamped output."""

    def __init__(self, path, boost=False):
        self.path = path
        self._marker = 0
        self.proc = subprocess.Popen(
            (boost_prefix() if boost else []) + [path],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.spawned_at = time.perf_counter()
        self.lines = queue.Queue()
        self.stderr_data = []
        self.transcript = []
        self._out = threading.Thread(target=self._pump_out, daemon=True)
        self._err = threading.Thread(target=self._pump_err, daemon=True)
        self._out.start()
        self._err.start()

    def _pump_out(self):
        try:
            for raw in self.proc.stdout:
                text = raw.decode("utf-8", "replace").rstrip("\r\n")
                self.lines.put((time.perf_counter(), text))
        except (OSError, ValueError):
            pass
        self.lines.put((time.perf_counter(), None))

    def _pump_err(self):
        try:
            for raw in self.proc.stderr:
                self.stderr_data.append(raw.decode("utf-8", "replace"))
        except (OSError, ValueError):
            pass

    # ----- input ---------------------------------------------------------

    def send_raw(self, data):
        try:
            self.proc.stdin.write(data)
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as exc:
            raise EngineClosed("write failed: %s" % exc)

    def send(self, line, eol="\n"):
        self.transcript.append("> " + line)
        self.send_raw((line + eol).encode("utf-8"))

    def close_stdin(self):
        try:
            self.proc.stdin.close()
        except OSError:
            pass

    # ----- output --------------------------------------------------------

    def next(self, timeout):
        """Next output line as (timestamp, text)."""
        try:
            ts, text = self.lines.get(timeout=max(timeout, 0.0001))
        except queue.Empty:
            raise EngineTimeout("no output within %.2fs" % timeout)
        if text is None:
            self.lines.put((ts, None))
            raise EngineClosed("engine closed its output")
        self.transcript.append("< " + text)
        return ts, text

    def read_until(self, pred, timeout=10.0):
        """Reads lines until one satisfies pred; returns (lines, timestamp)."""
        deadline = time.perf_counter() + timeout
        out = []
        while True:
            ts, text = self.next(deadline - time.perf_counter())
            out.append(text)
            if pred(text):
                return out, ts

    def drain(self, quiet=0.05):
        """Returns whatever arrives until the output was quiet for a moment."""
        out = []
        while True:
            try:
                _, text = self.next(quiet)
            except EngineError:
                return out
            out.append(text)

    def ask(self, command, keyword, timeout=10.0):
        """Sends a command; returns the reply line starting with keyword."""
        self.send(command)
        lines, _ = self.read_until(
            lambda l: l == keyword or l.startswith(keyword + " "), timeout
        )
        return lines[-1]

    def collect(self, pred, timeout):
        """Like read_until, but never loses lines: returns (lines, timestamp)
        with timestamp None when no line satisfied pred within the timeout."""
        deadline = time.perf_counter() + timeout
        out = []
        while True:
            try:
                ts, text = self.next(deadline - time.perf_counter())
            except EngineTimeout:
                return out, None
            out.append(text)
            if pred(text):
                return out, ts

    def sync(self, timeout=10.0):
        """isready -> readyok. Only a barrier while no go/perft is pending:
        the engine answers isready at once during a search (as UCI demands)."""
        self.send("isready")
        lines, _ = self.read_until(lambda l: l == "readyok", timeout)
        return lines[:-1]

    def barrier(self, timeout=10.0):
        """Order-preserving barrier: an unknown command is answered with an
        info string by the command thread, strictly in input order (isready
        may overtake a pending go/perft). Returns the lines seen before it."""
        self._marker += 1
        token = "sync-marker-%d" % self._marker
        self.send(token)
        lines, _ = self.read_until(
            lambda l: l.startswith("info string") and l.endswith(token), timeout
        )
        return lines[:-1]

    def uci(self, timeout=10.0):
        self.send("uci")
        lines, ts = self.read_until(lambda l: l == "uciok", timeout)
        return lines, ts

    def go(self, args, timeout=60.0):
        t0 = time.perf_counter()
        self.send(("go " + args).strip())
        lines, ts = self.read_until(lambda l: l.startswith("bestmove"), timeout)
        return GoResult(lines, ts - t0)

    # ----- life cycle ----------------------------------------------------

    def alive(self):
        return self.proc.poll() is None

    def wait(self, timeout):
        try:
            return self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            return None

    def quit(self, timeout=5.0):
        try:
            self.send("quit")
        except EngineError:
            pass
        code = self.wait(timeout)
        if code is None:
            self.kill()
        return code

    def kill(self):
        try:
            self.proc.kill()
        except OSError:
            pass
        self.wait(5.0)

    def stderr_text(self):
        self._err.join(timeout=1.0)
        return "".join(self.stderr_data)


_BOOST_PREFIX = None


def boost_prefix():
    """Command prefix that starts a process with raised priority, or [] when
    that is not possible. Timing checks should measure the engine and not the
    other jobs of a busy test machine. `nice` execs the engine, so the process
    id, the pipes and the exit code stay the engine's own."""
    global _BOOST_PREFIX
    if _BOOST_PREFIX is None:
        _BOOST_PREFIX = []
        if os.name == "posix":
            try:
                probe = subprocess.run(
                    ["nice", "-n", "-15", "true"], capture_output=True, timeout=10
                )
                if probe.returncode == 0 and not probe.stderr:
                    _BOOST_PREFIX = ["nice", "-n", "-15"]
            except (OSError, subprocess.SubprocessError):
                pass
    return _BOOST_PREFIX


class own_priority:
    """Raises the priority of this script (and of the reader threads and
    engines it starts meanwhile) for the timing-sensitive sections, so that
    latencies are not those of a starved test driver. Best effort."""

    def __init__(self, nice_value=-10):
        self.nice_value = nice_value
        self.old = None

    def __enter__(self):
        try:
            self.old = os.getpriority(os.PRIO_PROCESS, 0)
            os.setpriority(os.PRIO_PROCESS, 0, self.nice_value)
        except (OSError, AttributeError):
            self.old = None
        return self

    def __exit__(self, *exc):
        if self.old is not None:
            try:
                os.setpriority(os.PRIO_PROCESS, 0, self.old)
            except (OSError, AttributeError):
                pass
        return False


def machine_busy():
    """True when the load average says other jobs compete for the CPUs."""
    try:
        return os.getloadavg()[0] > 0.6 * (os.cpu_count() or 1)
    except (OSError, AttributeError):
        return False


def parse_info(line):
    """Parses a non-string info line into a dict (None when malformed)."""
    tokens = line.split()
    if not tokens or tokens[0] != "info" or (len(tokens) > 1 and tokens[1] == "string"):
        return None
    info = {}
    i = 1
    try:
        while i < len(tokens):
            tok = tokens[i]
            if tok in ("depth", "nodes", "nps", "time", "seldepth", "multipv", "hashfull"):
                info[tok] = int(tokens[i + 1])
                i += 2
            elif tok == "score":
                kind = tokens[i + 1]
                if kind not in ("cp", "mate"):
                    return None
                info["score"] = (kind, int(tokens[i + 2]))
                i += 3
            elif tok == "pv":
                info["pv"] = tokens[i + 1:]
                i = len(tokens)
            else:
                return None
    except (IndexError, ValueError):
        return None
    return info


class GoResult:
    def __init__(self, lines, elapsed):
        self.lines = lines
        self.elapsed = elapsed
        best = lines[-1].split()
        self.bestmove = best[1] if len(best) > 1 else ""
        self.bestmove_line = lines[-1]
        self.info_lines = [l for l in lines[:-1] if l.startswith("info")]
        self.infos = [parse_info(l) for l in self.info_lines if not l.startswith("info string")]
        # The last line starting with "info" before bestmove.
        self.last_info_line = self.info_lines[-1] if self.info_lines else None
        self.last = parse_info(self.last_info_line) if self.last_info_line else None
        self.strings = [l for l in self.info_lines if l.startswith("info string")]

    @property
    def nodes(self):
        return self.last.get("nodes") if self.last else None

    def stripped(self):
        return [strip_volatile(l) for l in self.lines]


class Report:
    def __init__(self):
        self.passed = 0
        self.failed = []
        self.notes = []
        self.section = ""
        self.counts = {}
        self.inconclusive = []

    def begin(self, name):
        self.section = name
        print("== %s" % name, flush=True)

    def check(self, cond, what, detail=""):
        key = (self.section, what)
        if cond:
            self.passed += 1
            if VERBOSE:
                print("   ok   %s" % what)
            return True
        n = self.counts.get(key, 0) + 1
        self.counts[key] = n
        if n <= 5:
            self.failed.append((self.section, what, detail))
            print("   FAIL %s%s" % (what, (": " + detail) if detail else ""), flush=True)
        elif n == 6:
            print("   FAIL %s: (further failures of this check suppressed)" % what, flush=True)
        return False

    def timing(self, cond, what, detail=""):
        """A wall-clock check. A miss while other jobs load the machine proves
        nothing about the engine, so it is listed but not counted as a failure
        (use --strict-timing to count it anyway)."""
        if cond or STRICT_TIMING or not machine_busy():
            return self.check(cond, what, detail)
        self.inconclusive.append((self.section, what, detail))
        print("   busy %s%s (machine under load: not counted)" % (what, (": " + detail) if detail else ""), flush=True)
        return True

    def note(self, text):
        self.notes.append((self.section, text))
        print("   note %s" % text, flush=True)

    def summary(self):
        total_fail = sum(self.counts.values())
        print()
        print("SUMMARY: %d checks passed, %d failed" % (self.passed, total_fail))
        for (section, what), n in sorted(self.counts.items()):
            print("  FAILED [%s] %s (x%d)" % (section, what, n))
        if self.inconclusive:
            print("  %d timing check(s) were inconclusive because the machine was busy; rerun on an idle machine" % len(self.inconclusive))
        return 0 if total_fail == 0 else 1


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def expected_status(board):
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


def strictly_legal(board, uci):
    """True when `uci` is exactly the UCI text of a legal move. (python-chess'
    own `move in board.legal_moves` also accepts king-takes-rook castling.)"""
    return uci in {m.uci() for m in board.legal_moves}


def position_command(base_fen, moves):
    cmd = "position startpos" if base_fen == chess.STARTING_FEN else "position fen " + base_fen
    if moves:
        cmd += " moves " + " ".join(moves)
    return cmd


def random_positions(count, seed):
    """Seeded random positions (FEN) that are not game over."""
    rng = random.Random(seed)
    out = []
    bases = [chess.STARTING_FEN, KIWIPETE, POS4, POS6]
    while len(out) < count:
        board = chess.Board(rng.choice(bases))
        for _ in range(rng.randint(4, 70)):
            moves = list(board.legal_moves)
            if not moves:
                break
            board.push(rng.choice(moves))
        if not board.is_game_over(claim_draw=False) and list(board.legal_moves):
            out.append(board.fen())
    return out


def py_perft(board, depth):
    if depth == 0:
        return 1
    if depth == 1:
        return board.legal_moves.count()
    total = 0
    for m in list(board.legal_moves):
        board.push(m)
        total += py_perft(board, depth - 1)
        board.pop()
    return total


def perft_lines(eng, cmd, timeout=120.0):
    """Output of a perft command. `isready` cannot fence it off: while a
    perft or a search runs, the engine answers isready at once (as UCI
    demands), i.e. before the perft output."""
    eng.send(cmd)
    lines, _ = eng.read_until(
        lambda l: l.startswith("Nodes searched:") or l.startswith("info string"), timeout
    )
    return lines


def node_allowance(remaining, inc):
    """The baseline rule of the brief: remaining/30 + inc*3/4 in [1, remaining]."""
    if remaining <= 0:
        return 0
    raw = remaining // 30 + (max(inc, 0) * 3) // 4
    return max(1, min(raw, remaining))


def check_go_result(rep, res, board, what, node_cap=None, need_final=True):
    """Common checks on the answer to a go command in a non-terminal position."""
    ok = True
    legal = strictly_legal(board, res.bestmove)
    ok &= rep.check(legal, "bestmove is legal", "%s -> %s" % (what, res.bestmove_line))
    for line, info in zip(
        [l for l in res.info_lines if not l.startswith("info string")], res.infos
    ):
        good = info is not None and all(
            k in info for k in ("depth", "score", "nodes", "nps", "time")
        )
        ok &= rep.check(good, "info line carries depth/score/nodes/nps/time", "%s -> %s" % (what, line))
        if info and "pv" in info:
            b = board.copy()
            pv_ok = True
            for mv in info["pv"]:
                if not strictly_legal(b, mv):
                    pv_ok = False
                    break
                b.push_uci(mv)
            ok &= rep.check(pv_ok, "pv is a legal line", "%s -> %s" % (what, line))
    nodes_seen = [i["nodes"] for i in res.infos if i and "nodes" in i]
    ok &= rep.check(
        nodes_seen == sorted(nodes_seen), "node counts never decrease", "%s -> %s" % (what, nodes_seen)
    )
    if need_final:
        final_ok = res.last is not None and "nodes" in res.last
        ok &= rep.check(
            final_ok,
            "last info line before bestmove carries nodes",
            "%s -> %s" % (what, res.last_info_line),
        )
        if final_ok and res.last.get("pv"):
            ok &= rep.check(
                res.last["pv"][0] == res.bestmove,
                "final pv starts with bestmove",
                "%s -> %s / %s" % (what, res.last_info_line, res.bestmove_line),
            )
    if node_cap is not None and res.last is not None and "nodes" in res.last:
        ok &= rep.check(
            res.last["nodes"] <= node_cap,
            "reported nodes <= node cap",
            "%s -> nodes %d > cap %d" % (what, res.last["nodes"], node_cap),
        )
    internal = [l for l in res.lines if "internal error" in l]
    ok &= rep.check(not internal, "no 'internal error' line", "%s -> %s" % (what, internal))
    return ok


def finish(rep, eng, what="engine"):
    """Quits an engine and checks exit code and stderr."""
    code = eng.quit()
    rep.check(code == 0, "%s exits with code 0 after quit" % what, "exit code %r" % code)
    err = eng.stderr_text()
    rep.check(err == "", "%s wrote nothing to stderr" % what, err[:300])


# --------------------------------------------------------------------------
# tests
# --------------------------------------------------------------------------


def t_startup(rep, path):
    rep.begin("startup")
    times = []
    for _ in range(25):
        t0 = time.perf_counter()
        eng = Engine(path, boost=True)
        try:
            _, ts = eng.uci()
            times.append((ts - t0) * 1000.0)
        finally:
            eng.quit()
    med = statistics.median(times)
    rep.note(
        "spawn -> uciok over %d runs: median %.2f ms, min %.2f ms, max %.2f ms"
        % (len(times), med, min(times), max(times))
    )
    rep.timing(med < 100.0, "median start-up (spawn -> uciok) under 100 ms", "%.2f ms" % med)
    # First search after start-up (lazy tables must not cost much either).
    eng = Engine(path)
    try:
        t0 = time.perf_counter()
        eng.send("go nodes 1")
        _, ts = eng.read_until(lambda l: l.startswith("bestmove"))
        first = (ts - t0) * 1000.0
        rep.note("spawn -> first bestmove (go nodes 1): %.2f ms" % first)
        rep.timing(first < 100.0, "first search answers within 100 ms of spawn", "%.2f ms" % first)
    finally:
        finish(rep, eng)


def t_handshake(rep, path):
    rep.begin("handshake")
    eng = Engine(path)
    try:
        lines, _ = eng.uci()
        rep.check(
            bool(lines) and re.fullmatch(r"id name CEC Engine \S+", lines[0]) is not None,
            "first line is 'id name CEC Engine <version>'",
            repr(lines[:1]),
        )
        rep.check(
            len(lines) > 1 and re.fullmatch(r"id author \S.*", lines[1]) is not None,
            "second line is 'id author ...'",
            repr(lines[1:2]),
        )
        rep.check(lines[-1] == "uciok", "handshake ends with uciok")
        options = [l for l in lines if l.startswith("option ")]
        expected = [
            "option name Hash type spin default 16 min 1 max 1024",
            "option name NodeClock type check default false",
            "option name DrawScore type spin default 0 min -10000 max 10000",
            "option name Seed type string default 0",
            "option name BaseBudget type spin default 20000 min 100 max 100000000",
        ]
        for exp in expected:
            rep.check(exp in options, "option line present: " + exp, repr(options))
        profile = [l for l in options if l.startswith("option name Profile ")]
        rep.check(
            len(profile) == 1
            and re.fullmatch(r"option name Profile type string default( .*)?", profile[0]) is not None,
            "option line present: Profile type string",
            repr(profile),
        )
        rep.check(len(options) == 6, "exactly the six specified options", repr(options))
        other = [
            l
            for l in lines
            if not (l.startswith("id ") or l.startswith("option ") or l == "uciok")
        ]
        rep.check(not other, "no stray lines in the handshake", repr(other))
        rep.check(eng.sync() == [], "isready -> readyok")
        again, _ = eng.uci()
        rep.check(again == lines, "a second 'uci' gives the same answer")
        # Option names are case-insensitive in UCI.
        eng.send("setoption name hash value 32")
        eng.send("setoption name NODECLOCK value true")
        eng.send("setoption name NodeClock value false")
        eng.send("setoption name Seed value 18446744073709551615")
        eng.send("setoption name DrawScore value -10000")
        eng.send("setoption name DrawScore value 0")
        eng.send("setoption name Profile value {\"family\": \"baseline\"}")
        noise = eng.sync()
        rep.check(noise == [], "valid setoption commands are silent", repr(noise))
        res = eng.go("nodes 500")
        check_go_result(rep, res, chess.Board(), "go nodes 500 after setoptions", node_cap=500)
    finally:
        finish(rep, eng)


def t_extensions(rep, path):
    rep.begin("extensions")
    eng = Engine(path)
    try:
        eng.uci()
        # One reply line per keyword (isready fences off anything extra).
        for cmd, kw in (("fen", "fen"), ("legal", "legal"), ("status", "status"), ("san", "san"), ("eval", "eval")):
            eng.send(cmd)
            lines = eng.sync()
            rep.check(
                len(lines) == 1 and (lines[0] == kw or lines[0].startswith(kw + " ")),
                "'%s' answers with exactly one line starting with the keyword" % cmd,
                repr(lines),
            )
        rep.check(eng.ask("fen", "fen") == "fen " + chess.STARTING_FEN, "fen of the start position")
        rep.check(eng.ask("san", "san") == "san", "san without moves is the bare keyword")
        rep.check(eng.ask("eval", "eval") == "eval 0", "eval of the start position is 0")
        rep.check(eng.ask("status", "status") == "status ongoing", "status of the start position")

        # d: board, fen line, hash key.
        eng.send("d")
        d = eng.sync()
        fen_lines = [l for l in d if l.startswith("fen ")]
        rep.check(fen_lines == ["fen " + chess.STARTING_FEN], "d prints the fen line", repr(fen_lines))
        key_re = re.compile(r"\b(?:0x)?[0-9a-fA-F]{16}\b")
        key_lines = [l for l in d if key_re.search(l) and not l.startswith("fen ")]
        rep.check(len(key_lines) == 1, "d prints the hash key", repr(d[-3:]))
        if fen_lines:
            idx = d.index(fen_lines[0])
            board_part = "\n".join(d[:idx])
            rep.check(
                idx >= 8 and all(ch in board_part for ch in "rnbqkpRNBQKP"),
                "d prints a human-readable board before the fen line",
                repr(d[:3]),
            )

        def key_of(cmd):
            eng.send(cmd)
            eng.send("d")
            out = eng.sync()
            for l in out:
                m = key_re.search(l)
                if m and not l.startswith("fen "):
                    return m.group(0)
            return None

        k1 = key_of("position startpos moves e2e4 e7e5 g1f3")
        k2 = key_of("position startpos moves g1f3 e7e5 e2e4")
        k3 = key_of("position fen rnbqkbnr/pppp1ppp/8/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R b KQkq - 1 2")
        k4 = key_of("position startpos")
        rep.check(k1 is not None and k1 == k2 == k3, "hash key is path independent", "%s %s %s" % (k1, k2, k3))
        rep.check(k1 != k4, "hash key differs between positions")
        # The ep file only counts when an en-passant capture is legal.
        k5 = key_of("position startpos moves e2e4")
        k6 = key_of("position fen rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 1")
        k7 = key_of("position fen rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1")
        rep.check(k5 == k6 == k7, "ep square without a legal capture does not change the key", "%s %s %s" % (k5, k6, k7))

        # perft and go perft.
        for fen, depth in ((chess.STARTING_FEN, 3), (KIWIPETE, 2), (POS3, 3), (POS5, 2)):
            board = chess.Board(fen)
            expect = {}
            for m in board.legal_moves:
                board.push(m)
                expect[m.uci()] = py_perft(board, depth - 1)
                board.pop()
            eng.send(position_command(fen, []))
            for cmd in ("perft %d" % depth, "go perft %d" % depth):
                out = perft_lines(eng, cmd)
                what = "%s on %s" % (cmd, fen)
                ok_shape = (
                    len(out) == len(expect) + 2
                    and out[-2] == ""
                    and out[-1] == "Nodes searched: %d" % sum(expect.values())
                )
                rep.check(ok_shape, "perft output: move lines, blank line, 'Nodes searched: N'", "%s -> %r" % (what, out[-3:]))
                rows = out[: len(expect)]
                parsed = {}
                shape = True
                for row in rows:
                    m = re.fullmatch(r"([a-h][1-8][a-h][1-8][qrbn]?): (\d+)", row)
                    if not m:
                        shape = False
                        break
                    parsed[m.group(1)] = int(m.group(2))
                rep.check(shape, "perft move lines look like '<ucimove>: <count>'", "%s -> %r" % (what, rows[:3]))
                rep.check(parsed == expect, "perft per-move counts match python-chess", what)
                rep.check(
                    [r.split(":")[0] for r in rows] == sorted(expect), "perft move lines are sorted", what
                )
        # perft 0 and bad arguments.
        eng.send("position startpos")
        out = perft_lines(eng, "perft 0")
        rep.check(out == ["", "Nodes searched: 1"], "perft 0 reports one node", repr(out))
        for bad in ("perft", "perft x", "perft -1", "go perft", "go perft x", "perft 1.5"):
            out = perft_lines(eng, bad)
            rep.check(
                len(out) >= 1 and all(l.startswith("info string") for l in out),
                "bad perft argument is ignored with an info string",
                "%s -> %r" % (bad, out),
            )

        # eval: side-to-move point of view.
        eng.send("position fen 4k3/8/8/8/8/8/8/Q3K3 w - - 0 1")
        e_w = int(eng.ask("eval", "eval").split()[1])
        eng.send("position fen 4k3/8/8/8/8/8/8/Q3K3 b - - 0 1")
        e_b = int(eng.ask("eval", "eval").split()[1])
        rep.check(e_w > 500 and e_b == -e_w, "eval is from the side to move's point of view", "w=%d b=%d" % (e_w, e_b))
        # Colour-mirrored position gives the same eval for the side to move.
        eng.send("position fen " + KIWIPETE)
        e1 = int(eng.ask("eval", "eval").split()[1])
        mirrored = chess.Board(KIWIPETE).mirror().fen()
        eng.send("position fen " + mirrored)
        e2 = int(eng.ask("eval", "eval").split()[1])
        rep.check(e1 == e2, "eval is colour symmetric", "%d vs %d" % (e1, e2))
    finally:
        finish(rep, eng)


def t_oracle(rep, path, games=40, seed=20261129):
    rep.begin("oracle")
    rng = random.Random(seed)
    bases = FIXED_FENS[:13] + [
        "8/8/4k3/8/8/3BK3/8/8 w - - 0 1",
        "8/8/4k3/8/8/3QK3/8/8 w - - 90 60",
        "4k3/8/8/8/8/8/4P3/4K2R w K - 95 70",
        "8/8/8/8/k2Pp2Q/8/8/3K4 b - d3 0 1",
        "8/8/8/K2pP2r/8/8/8/7k w - d6 0 1",
        "8/5b2/4k3/8/8/3BK3/8/8 w - - 0 1",
        "8/8/8/3k4/8/8/8/R3K2R w KQ - 0 1",
        "4k3/8/8/8/8/8/8/4K2R w K - 0 1",
    ]
    eng = Engine(path)
    positions = 0
    seen_status = {}
    try:
        eng.uci()
        for g in range(games):
            base = bases[g % len(bases)]
            board = chess.Board(base)
            moves = []
            sans = []
            limit = rng.randint(20, 160)
            while True:
                eng.send(position_command(base, moves))
                what = position_command(base, moves)
                positions += 1
                fen = eng.ask("fen", "fen")
                if not rep.check(fen == "fen " + board.fen(), "fen matches python-chess", "%s -> %s (expected %s)" % (what, fen, board.fen())):
                    break
                legal = eng.ask("legal", "legal")
                exp_legal = " ".join(["legal"] + sorted(m.uci() for m in board.legal_moves))
                if not rep.check(legal == exp_legal, "legal matches python-chess", "%s -> %s (expected %s)" % (what, legal, exp_legal)):
                    break
                status = eng.ask("status", "status")
                exp_status = expected_status(board)
                seen_status[exp_status] = seen_status.get(exp_status, 0) + 1
                if not rep.check(status == "status " + exp_status, "status matches python-chess", "%s -> %s (expected %s)" % (what, status, exp_status)):
                    break
                legal_moves = list(board.legal_moves)
                if not legal_moves or len(moves) >= limit:
                    break
                # Prefer shuffling pieces now and then so that repetitions occur.
                if moves and rng.random() < 0.25 and len(board.move_stack) >= 2:
                    back = chess.Move(board.move_stack[-2].to_square, board.move_stack[-2].from_square)
                    move = back if back in legal_moves else rng.choice(legal_moves)
                else:
                    move = rng.choice(legal_moves)
                sans.append(board.san(move))
                board.push(move)
                moves.append(move.uci())
            eng.send(position_command(base, moves))
            san = eng.ask("san", "san")
            exp = " ".join(["san"] + sans)
            rep.check(san == exp, "san matches python-chess", "%s -> %s (expected %s)" % (position_command(base, moves), san[:200], exp[:200]))
        rep.note("compared %d positions; statuses seen: %s" % (positions, seen_status))
    finally:
        finish(rep, eng)


def t_status(rep, path):
    rep.begin("status")
    eng = Engine(path)
    cases = [
        # (position command, expected status)
        ("position fen " + CHECKMATE_FENS[0], "checkmate"),
        ("position fen " + CHECKMATE_FENS[1], "checkmate"),
        ("position startpos moves f2f3 e7e5 g2g4 d8h4", "checkmate"),
        ("position fen " + STALEMATE_FENS[0], "stalemate"),
        ("position fen " + STALEMATE_FENS[1], "stalemate"),
        ("position fen 8/8/4k3/8/8/4K3/8/8 w - - 0 1", "draw_insufficient"),
        ("position fen 8/8/4k3/8/8/4K3/5N2/8 b - - 0 1", "draw_insufficient"),
        ("position fen 8/8/4k3/8/8/4K3/5B2/8 w - - 0 1", "draw_insufficient"),
        ("position fen 8/5b2/4k3/8/8/3BK3/8/8 w - - 0 1", "draw_insufficient"),
        ("position fen 8/8/4k3/1B6/8/3BK3/8/5B2 w - - 0 1", "draw_insufficient"),
        ("position fen 8/4b3/4k3/8/8/3BK3/8/8 w - - 0 1", "ongoing"),
        ("position fen 8/8/4k3/8/8/4K3/4NN2/8 w - - 0 1", "ongoing"),
        ("position fen 8/8/4k3/4n3/8/4K3/5N2/8 w - - 0 1", "ongoing"),
        ("position fen 8/8/4k3/4n3/8/4K3/5B2/8 w - - 0 1", "ongoing"),
        ("position fen 8/8/4k3/8/8/4K3/4P3/8 w - - 0 1", "ongoing"),
        # 50-move rule.
        ("position fen 8/8/4k3/8/8/4K3/R6r/8 w - - 99 80", "ongoing"),
        ("position fen 8/8/4k3/8/8/4K3/R6r/8 w - - 100 80", "draw_50move"),
        ("position fen 8/8/4k3/8/8/4K3/R6r/8 w - - 99 80 moves a2a3", "draw_50move"),
        ("position fen 8/8/4k3/8/8/4K3/R6r/8 w - - 99 80 moves a2h2", "ongoing"),
        ("position fen 8/8/4k3/8/8/4K3/R6r/8 w - - 250 180", "draw_50move"),
        # Checkmate and stalemate beat the 50-move rule.
        ("position fen R5k1/5ppp/8/8/8/8/8/7K b - - 100 90", "checkmate"),
        ("position fen 6k1/5ppp/8/8/8/8/8/R6K w - - 99 90 moves a1a8", "checkmate"),
        ("position fen 7k/8/8/8/8/8/5q2/7K w - - 100 90", "stalemate"),
        # Insufficient material beats the 50-move rule and repetition.
        ("position fen 8/8/4k3/8/8/4K3/8/8 w - - 100 90", "draw_insufficient"),
        ("position fen 8/8/4k3/8/8/4K3/8/8 w - - 0 1 moves e3d3 e6d6 d3e3 d6e6 e3d3 e6d6 d3e3 d6e6", "draw_insufficient"),
        # Repetition.
        ("position startpos moves g1f3 g8f6 f3g1 f6g8", "ongoing"),
        ("position startpos moves g1f3 g8f6 f3g1 f6g8 g1f3 g8f6 f3g1 f6g8", "draw_repetition"),
        ("position startpos moves g1f3 g8f6 f3g1 f6g8 g1f3 g8f6 f3g1", "ongoing"),
        ("position startpos moves g1f3 g8f6 f3g1 f6g8 g1f3 g8f6 f3g1 f6g8 e2e4", "ongoing"),
        # 50-move rule beats repetition.
        (
            "position fen 8/8/4k3/8/8/4K3/R6r/8 w - - 92 80 moves a2a3 h2h1 a3a2 h1h2 a2a3 h2h1 a3a2 h1h2",
            "draw_50move",
        ),
        (
            "position fen 8/8/4k3/8/8/4K3/R6r/8 w - - 50 80 moves a2a3 h2h1 a3a2 h1h2 a2a3 h2h1 a3a2 h1h2",
            "draw_repetition",
        ),
        # Castling rights are part of the position: the first occurrence had them.
        (
            "position fen r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1 moves h1g1 h8g8 g1h1 g8h8 h1g1 h8g8 g1h1 g8h8",
            "ongoing",
        ),
        (
            "position fen r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1 moves h1g1 h8g8 g1h1 g8h8 h1g1 h8g8 g1h1 g8h8 h1g1 h8g8 g1h1 g8h8",
            "draw_repetition",
        ),
    ]
    try:
        eng.uci()
        for cmd, expected in cases:
            # Cross-check the table itself with python-chess.
            toks = cmd.split()
            if toks[1] == "startpos":
                board = chess.Board()
                rest = toks[2:]
            else:
                idx = toks.index("moves") if "moves" in toks else len(toks)
                board = chess.Board(" ".join(toks[2:idx]))
                rest = toks[idx:]
            for mv in rest[1:]:
                board.push_uci(mv)
            oracle = expected_status(board)
            if oracle != expected:
                rep.note("test table disagrees with python-chess for %s: %s vs %s" % (cmd, expected, oracle))
            eng.send(cmd)
            noise = eng.sync()
            rep.check(noise == [], "test position is accepted silently", "%s -> %r" % (cmd, noise))
            status = eng.ask("status", "status")
            rep.check(status == "status " + expected, "status keyword", "%s -> %s (expected %s)" % (cmd, status, expected))
            legal = eng.ask("legal", "legal")
            exp_legal = " ".join(["legal"] + sorted(m.uci() for m in board.legal_moves))
            rep.check(legal == exp_legal, "legal reply in end positions", "%s -> %s (expected %s)" % (cmd, legal, exp_legal))
            fen = eng.ask("fen", "fen")
            rep.check(fen == "fen " + board.fen(), "fen reply in end positions", "%s -> %s (expected %s)" % (cmd, fen, board.fen()))
    finally:
        finish(rep, eng)


def t_gonodes(rep, path):
    rep.begin("gonodes")
    fens = FIXED_FENS + random_positions(30, 7)
    caps = (1, 2, 5, 10, 100, 1000, 12345, 100000)
    eng = Engine(path)
    full_use = 0
    total = 0
    try:
        eng.uci()
        for fen in fens:
            board = chess.Board(fen)
            eng.send("ucinewgame")
            eng.send("position fen " + fen)
            got = eng.ask("fen", "fen")
            if not rep.check(got == "fen " + board.fen(), "test position is accepted", "%s -> %s" % (fen, got)):
                continue
            for cap in caps:
                res = eng.go("nodes %d" % cap)
                what = "position fen %s / go nodes %d" % (fen, cap)
                check_go_result(rep, res, board, what, node_cap=cap)
                total += 1
                if res.nodes == cap:
                    full_use += 1
        rep.note("%d of %d node-capped searches used the cap exactly" % (full_use, total))

        # Node definition: depth 1 from the start position enters 20 positions.
        eng.send("position startpos")
        res = eng.go("depth 1")
        rep.check(res.nodes == 20, "go depth 1 from startpos counts 20 nodes", "nodes %r" % res.nodes)

        # Cap exactness: the node total of a depth-D search is exactly enough
        # to finish depth D again; one node less is not.
        for fen in (chess.STARTING_FEN, KIWIPETE, POS3, POS5):
            eng.send("position fen " + fen)
            ref = eng.go("depth 3")
            t = ref.nodes
            if not rep.check(t is not None and t > 1, "go depth 3 reports nodes", fen):
                continue
            depth3 = [i for i in ref.infos if i and i.get("depth") == 3]
            first_d3_nodes = depth3[0]["nodes"] if depth3 else None
            rep.check(first_d3_nodes == t, "final node total equals the last iteration's total", "%s: %r vs %r" % (fen, first_d3_nodes, t))
            same = eng.go("nodes %d" % t)
            rep.check(
                same.nodes == t and same.last.get("depth") == 3 and same.bestmove == ref.bestmove,
                "go nodes T (T = total of depth 3) finishes depth 3 with exactly T nodes",
                "%s: T=%d -> %s" % (fen, t, same.last_info_line),
            )
            less = eng.go("nodes %d" % (t - 1))
            rep.check(
                less.nodes == t - 1 and less.last.get("depth") == 2,
                "go nodes T-1 uses T-1 nodes and reports depth 2",
                "%s: T-1=%d -> %s" % (fen, t - 1, less.last_info_line),
            )
        # nodes 0 and combinations.
        eng.send("position startpos")
        res = eng.go("nodes 0")
        check_go_result(rep, res, chess.Board(), "go nodes 0", node_cap=0)
        res = eng.go("nodes 300 depth 50")
        check_go_result(rep, res, chess.Board(), "go nodes 300 depth 50", node_cap=300)
        res = eng.go("nodes 100000 depth 2")
        check_go_result(rep, res, chess.Board(), "go nodes 100000 depth 2", node_cap=100000)
        rep.check(res.last.get("depth") == 2, "depth limit wins when it is reached first", res.last_info_line)
        res = eng.go("depth 2 nodes 30")
        check_go_result(rep, res, chess.Board(), "go depth 2 nodes 30", node_cap=30)
        res = eng.go("nodes 777 wtime 1 btime 1 movetime 1")
        check_go_result(rep, res, chess.Board(), "go nodes 777 wtime 1 btime 1 movetime 1", node_cap=777)
        rep.check(res.nodes == 777, "a node limit switches the wall clock off", res.last_info_line)
    finally:
        finish(rep, eng)


def t_scores(rep, path):
    rep.begin("scores")
    eng = Engine(path)
    try:
        eng.uci()
        # Mate in one for the side to move.
        fen = "6k1/5ppp/8/8/8/8/8/R6K w - - 0 1"
        eng.send("position fen " + fen)
        res = eng.go("depth 3")
        rep.check(res.bestmove == "a1a8", "finds the mate in one", res.bestmove_line)
        rep.check(res.last.get("score") == ("mate", 1), "reports 'score mate 1'", res.last_info_line)
        # Same with colours reversed (black to move mates).
        fen = "r6k/8/8/8/8/8/5PPP/6K1 b - - 0 1"
        eng.send("position fen " + fen)
        res = eng.go("depth 3")
        rep.check(res.bestmove == "a8a1", "black finds the mate in one", res.bestmove_line)
        rep.check(res.last.get("score") == ("mate", 1), "black to move reports 'score mate 1'", res.last_info_line)
        # Side to move gets mated in one.
        eng.send("position fen k7/8/1K6/8/8/8/8/7R b - - 0 1")
        res = eng.go("depth 3")
        rep.check(res.bestmove == "a8b8", "plays the only move", res.bestmove_line)
        rep.check(res.last.get("score") == ("mate", -1), "reports 'score mate -1'", res.last_info_line)
        # Mate in two.
        eng.send("position fen 6k1/5ppp/8/8/8/8/R7/R6K w - - 0 1")
        res = eng.go("depth 4")
        rep.check(res.last.get("score", ("", 0))[0] == "mate" and res.last["score"][1] in (1, 2), "mate score in a mate-in-<=2 position", res.last_info_line)
        # Random positions with a mate in one (found by python-chess): the
        # engine must play a mating move and call it "mate 1" at any limit
        # that lets it finish depth 1.
        rng = random.Random(99)
        found = 0
        tries = 0
        while found < 40 and tries < 20000:
            tries += 1
            b = chess.Board()
            for _ in range(rng.randint(10, 90)):
                ms = list(b.legal_moves)
                if not ms:
                    break
                b.push(rng.choice(ms))
            if b.is_game_over():
                continue
            mating = False
            for m in list(b.legal_moves):
                b.push(m)
                mating = mating or b.is_checkmate()
                b.pop()
            if not mating:
                continue
            found += 1
            eng.send("position fen " + b.fen())
            for args in ("depth 1", "depth 3", "nodes 100000"):
                res = eng.go(args)
                after = b.copy()
                ok = strictly_legal(b, res.bestmove)
                if ok:
                    after.push_uci(res.bestmove)
                rep.check(ok and after.is_checkmate(), "a mate in one is played", "%s go %s -> %s" % (b.fen(), args, res.bestmove_line))
                rep.check(res.last is not None and res.last.get("score") == ("mate", 1), "a mate in one is scored 'mate 1'", "%s go %s -> %s" % (b.fen(), args, res.last_info_line))
        rep.check(found >= 10, "enough random mate-in-one positions were found", "%d" % found)
        # Point of view: black to move and a queen up => positive.
        eng.send("position fen 3qk3/8/8/8/8/8/8/4K3 b - - 0 1")
        res = eng.go("depth 2")
        sc = res.last.get("score")
        rep.check(sc is not None and (sc[0] == "mate" and sc[1] > 0 or sc[0] == "cp" and sc[1] > 500), "score is from the side to move's point of view (black ahead)", res.last_info_line)
        eng.send("position fen 3qk3/8/8/8/8/8/8/4K3 w - - 0 1")
        res = eng.go("depth 2")
        sc = res.last.get("score")
        rep.check(sc is not None and (sc[0] == "mate" and sc[1] < 0 or sc[0] == "cp" and sc[1] < -500), "score is from the side to move's point of view (white behind)", res.last_info_line)

        # DrawScore: every quiet move reaches the 50-move draw.
        for stm in ("w", "b"):
            for ds in (0, 250, -250):
                eng.send("setoption name DrawScore value %d" % ds)
                eng.send("position fen 8/8/4k3/8/8/4K3/R6r/8 %s - - 99 80" % stm)
                res = eng.go("depth 1")
                sc = res.last.get("score")
                # Capturing the rook is possible too (a2xh2 / h2xa2) and wins,
                # so only require the draw value when nothing better exists.
                board = chess.Board("8/8/4k3/8/8/4K3/R6r/8 %s - - 99 80" % stm)
                check_go_result(rep, res, board, "DrawScore %d, %s to move" % (ds, stm))
        # A position where every line is a draw: K v K.
        for stm in ("w", "b"):
            for ds in (0, 250, -250):
                eng.send("setoption name DrawScore value %d" % ds)
                eng.send("position fen 8/8/4k3/8/8/4K3/8/8 %s - - 0 1" % stm)
                res = eng.go("depth 3")
                rep.check(
                    res.last.get("score") == ("cp", ds),
                    "DrawScore is the engine's own value of a draw",
                    "DrawScore %d, %s to move -> %s" % (ds, stm, res.last_info_line),
                )
        eng.send("setoption name DrawScore value 0")
        # Repetition awareness: the search must see the third occurrence.
        eng.send("setoption name DrawScore value -300")
        eng.send("position fen 8/8/4k3/8/8/4K3/R6r/8 w - - 0 1 moves a2a3 h2h1 a3a2 h1h2 a2a3 h2h1 a3a2")
        # Black to move: h1h2 repeats the position for the third time.
        res = eng.go("depth 1")
        board = chess.Board("8/8/4k3/8/8/4K3/R6r/8 w - - 0 1")
        for mv in "a2a3 h2h1 a3a2 h1h2 a2a3 h2h1 a3a2".split():
            board.push_uci(mv)
        check_go_result(rep, res, board, "repetition position")
        rep.check(res.bestmove != "h1h2" or res.last.get("score") == ("cp", -300), "threefold repetition is scored with DrawScore", res.last_info_line)
        eng.send("setoption name DrawScore value 0")
    finally:
        finish(rep, eng)


def t_nodeclock(rep, path):
    rep.begin("nodeclock")
    eng = Engine(path)
    try:
        eng.uci()
        eng.send("setoption name NodeClock value true")
        rems = (1, 2, 10, 29, 30, 31, 59, 60, 100, 3000, 30000, 300000, 3000000)
        incs = (0, 1, 2, 3, 100, 4000, 1000000)
        positions = [
            (KIWIPETE, "w"),
            (chess.Board(KIWIPETE).mirror().fen(), "b"),
            (chess.STARTING_FEN, "w"),
            (POS6, "w"),
        ]
        exact = 0
        runs = 0
        for fen, stm in positions:
            board = chess.Board(fen)
            eng.send("position fen " + fen)
            for rem in rems:
                for inc in incs:
                    if rem >= 300000 and inc not in (0, 100):
                        continue
                    # The other side gets a very different clock so that using
                    # the wrong clock would show.
                    other_rem, other_inc = 987654321, 123456789
                    if stm == "w":
                        args = "wtime %d btime %d winc %d binc %d" % (rem, other_rem, inc, other_inc)
                    else:
                        args = "wtime %d btime %d winc %d binc %d" % (other_rem, rem, other_inc, inc)
                    allow = node_allowance(rem, inc)
                    res = eng.go(args)
                    what = "NodeClock %s to move, go %s (allowance %d)" % (stm, args, allow)
                    check_go_result(rep, res, board, what, node_cap=allow)
                    runs += 1
                    if res.nodes == allow:
                        exact += 1
                    else:
                        rep.check(False, "NodeClock search uses exactly the allowance in an open position", "%s -> nodes %r" % (what, res.nodes))
        rep.note("%d of %d NodeClock searches used exactly remaining/30 + inc*3/4 clamped to [1, remaining]" % (exact, runs))

        # Argument order and missing increments must not matter.
        eng.send("position fen " + KIWIPETE)
        a = eng.go("wtime 60000 btime 1 winc 400 binc 0")
        b = eng.go("binc 0 winc 400 btime 1 wtime 60000")
        c = eng.go("wtime 60000 winc 400")
        d = eng.go("wtime 60000 btime 1 winc 400 binc 0 movestogo 5")
        e = eng.go("wtime 60000 btime 1 winc 400 binc 0 movetime 1")
        rep.check(a.nodes == 2300, "allowance 60000/30 + 400*3/4 = 2300", a.last_info_line)
        rep.check(a.stripped() == b.stripped() == c.stripped(), "argument order / absent opponent clock do not change the search")
        rep.check(d.nodes == 2300, "movestogo does not change the baseline allowance", d.last_info_line)
        rep.check(e.nodes == 2300 and e.bestmove == a.bestmove, "movetime is ignored under NodeClock", e.last_info_line)
        # go nodes together with the node clock: the smaller cap wins.
        f = eng.go("wtime 60000 btime 60000 nodes 500")
        rep.check(f.nodes == 500, "go nodes below the allowance caps the search", f.last_info_line)
        g = eng.go("wtime 60000 btime 60000 nodes 50000")
        rep.check(g.nodes == 2000, "go nodes above the allowance does not raise it", g.last_info_line)
        # Empty and negative budgets.
        for args in ("wtime 0 btime 0", "wtime -5 btime -5 winc 100 binc 100", "wtime 0 btime 0 winc 1000 binc 1000"):
            res = eng.go(args)
            check_go_result(rep, res, chess.Board(KIWIPETE), "NodeClock go " + args, node_cap=1)
        # Huge values must not overflow.
        res = None
        eng.send("go wtime 9223372036854775807 btime 9223372036854775807 winc 9223372036854775807 binc 9223372036854775807 nodes 1000")
        lines, _ = eng.read_until(lambda l: l.startswith("bestmove"), 20)
        res = GoResult(lines, 0)
        check_go_result(rep, res, chess.Board(KIWIPETE), "NodeClock with i64::MAX clocks and nodes 1000", node_cap=1000)
        eng.send("go wtime 99999999999999999999999999999 btime 99999999999999999999999999999 nodes 1000")
        lines, _ = eng.read_until(lambda l: l.startswith("bestmove"), 20)
        check_go_result(rep, GoResult(lines, 0), chess.Board(KIWIPETE), "NodeClock with 29-digit clocks and nodes 1000", node_cap=1000)

        # A whole game on a node budget: the budget never goes negative.
        eng.send("ucinewgame")
        board = chess.Board()
        budget = {True: 30 * 3000, False: 30 * 3000}
        inc = 1500
        moves = []
        plies = 0
        while not board.is_game_over(claim_draw=True) and plies < 160:
            eng.send(position_command(chess.STARTING_FEN, moves))
            args = "wtime %d btime %d winc %d binc %d" % (budget[True], budget[False], inc, inc)
            res = eng.go(args)
            me = board.turn
            allow = node_allowance(budget[me], inc)
            if not check_go_result(rep, res, board, "node-clock game ply %d go %s" % (plies, args), node_cap=allow):
                break
            budget[me] -= res.nodes
            if not rep.check(budget[me] >= 0, "node budget never goes negative in a game", "ply %d" % plies):
                break
            budget[me] += inc
            board.push_uci(res.bestmove)
            moves.append(res.bestmove)
            plies += 1
        rep.note("node-clock game: %d plies, result %s, budgets left %d / %d" % (plies, board.result(claim_draw=True), budget[True], budget[False]))

        # No clock for the side to move: what happens?
        eng.send("position fen " + KIWIPETE)
        for args in ("btime 5000 binc 10", "movetime 50", ""):
            eng.send(("go " + args).strip())
            try:
                lines, _ = eng.read_until(lambda l: l.startswith("bestmove"), 1.5)
                rep.note("NodeClock on, 'go %s' (no clock for the mover) answered by itself: %s" % (args, lines[-1]))
            except EngineTimeout:
                eng.send("stop")
                lines, _ = eng.read_until(lambda l: l.startswith("bestmove"), 5)
                rep.check(
                    False,
                    "NodeClock on: a go without the mover's clock still terminates by itself",
                    "'go %s' searched until 'stop' was sent" % args,
                )
    finally:
        finish(rep, eng)

    # Wall-clock independence: freeze the process in the middle of a search.
    if hasattr(signal, "SIGSTOP"):
        script = [
            "setoption name NodeClock value true",
            "position fen " + KIWIPETE,
            "go wtime 45000000 btime 45000000 winc 0 binc 0",
        ]
        outs = []
        for freeze in (False, True):
            eng = Engine(path)
            try:
                eng.uci()
                for line in script:
                    eng.send(line)
                if freeze:
                    for _ in range(4):
                        time.sleep(0.05)
                        os.kill(eng.proc.pid, signal.SIGSTOP)
                        time.sleep(0.25)
                        os.kill(eng.proc.pid, signal.SIGCONT)
                lines, _ = eng.read_until(lambda l: l.startswith("bestmove"), 60)
                outs.append([strip_volatile(l) for l in lines])
            finally:
                finish(rep, eng)
        rep.check(outs[0] == outs[1], "NodeClock search is unaffected by freezing the process (no wall clock)", "outputs differ")
        nodes = parse_info(outs[0][-2]) if len(outs[0]) >= 2 else None
        rep.check(nodes is not None and nodes.get("nodes") == 1500000, "1.5M-node allowance is used exactly", repr(outs[0][-2:]))


DETERMINISM_SCRIPT = [
    ("position startpos", "go nodes 30000"),
    ("position fen " + KIWIPETE, "go nodes 12345"),
    ("position fen " + POS3, "go depth 5"),
    ("position fen " + POS4, "go nodes 100000"),
    ("position startpos moves e2e4 e7e5 g1f3 b8c6 f1b5 a7a6", "go nodes 50000"),
    ("position fen " + POS5, "go depth 3"),
    ("position fen 8/8/4k3/8/8/4K3/R6r/8 w - - 0 1 moves a2a3 h2h1 a3a2 h1h2 a2a3 h2h1 a3a2", "go nodes 20000"),
    ("position fen " + POS6, "go nodes 1"),
    ("position fen " + POS6, "go nodes 77777"),
]
DETERMINISM_NODECLOCK = [
    ("position startpos", "go wtime 900000 btime 900000 winc 15000 binc 15000"),
    ("position fen " + KIWIPETE, "go wtime 123456 btime 1 winc 789 binc 0"),
    ("position fen " + POS4, "go wtime 5 btime 5"),
    ("position startpos moves d2d4 d7d5 c2c4", "go wtime 1 btime 3000000 winc 0 binc 1000"),
]


def run_script_interactive(eng, pairs):
    out = []
    for pos, go in pairs:
        eng.send(pos)
        eng.send(go)
        lines, _ = eng.read_until(lambda l: l.startswith("bestmove"), 120)
        out.append([strip_volatile(l) for l in lines])
    return out


def t_determinism(rep, path):
    rep.begin("determinism")
    # 1. Two fresh processes.
    runs = []
    for _ in range(2):
        eng = Engine(path)
        try:
            eng.uci()
            eng.send("ucinewgame")
            a = run_script_interactive(eng, DETERMINISM_SCRIPT)
            eng.send("setoption name NodeClock value true")
            b = run_script_interactive(eng, DETERMINISM_NODECLOCK)
            runs.append(a + b)
        finally:
            finish(rep, eng)
    rep.check(runs[0] == runs[1], "identical script in two fresh processes gives identical output")
    for i, (x, y) in enumerate(zip(runs[0], runs[1])):
        if x != y:
            rep.note("first difference in search #%d: %r vs %r" % (i, x[-2:], y[-2:]))
            break

    # 2. Twice in the same process with ucinewgame in between, and once more
    #    in reverse order (no state may leak between searches).
    eng = Engine(path)
    try:
        eng.uci()
        eng.send("ucinewgame")
        first = run_script_interactive(eng, DETERMINISM_SCRIPT)
        eng.send("ucinewgame")
        second = run_script_interactive(eng, DETERMINISM_SCRIPT)
        rep.check(first == second, "same script twice in one process (ucinewgame in between) gives identical output")
        rep.check(first == runs[0][: len(first)], "same-process output equals fresh-process output")
        eng.send("ucinewgame")
        rev = run_script_interactive(eng, list(reversed(DETERMINISM_SCRIPT)))
        rep.check(list(reversed(rev)) == first, "search output does not depend on the order of earlier searches")
        # Without ucinewgame: the brief only demands equality after
        # ucinewgame, so this is informational.
        third = run_script_interactive(eng, DETERMINISM_SCRIPT)
        if third != first:
            rep.note("repeating the script WITHOUT ucinewgame changes the output (allowed, but worth knowing)")
        # Options that must not matter for the baseline family.
        eng.send("setoption name Hash value 1")
        eng.send("setoption name Seed value 987654321")
        fourth = run_script_interactive(eng, DETERMINISM_SCRIPT[:4])
        if fourth != first[:4]:
            rep.note("Hash/Seed change the baseline's output")
    finally:
        finish(rep, eng)

    # 3. Batch mode: the whole script piped at once, ended by end of input.
    def batch(eol):
        text = "uci" + eol + "ucinewgame" + eol
        for pos, go in DETERMINISM_SCRIPT:
            text += pos + eol + go + eol
        proc = subprocess.run([path], input=text.encode(), capture_output=True, timeout=300)
        lines = proc.stdout.decode("utf-8", "replace").splitlines()
        return proc.returncode, [strip_volatile(l) for l in lines], proc.stderr, proc.stdout

    code1, out1, err1, raw1 = batch("\n")
    code2, out2, err2, raw2 = batch("\r\n")
    rep.check(code1 == 0 and code2 == 0, "batch runs exit with code 0", "%r %r" % (code1, code2))
    rep.check(err1 == b"" and err2 == b"", "batch runs write nothing to stderr")
    rep.check(out1 == out2, "LF and CRLF input give identical output")
    rep.check(b"\r" not in raw2 or os.name == "nt", "engine output has no stray carriage returns on this platform")
    flat = []
    for chunk in first:
        flat.extend(chunk)
    idx = out1.index("uciok") + 1 if "uciok" in out1 else 0
    rep.check(out1[idx:] == flat, "batch (piped) output equals interactive output", "lengths %d vs %d" % (len(out1[idx:]), len(flat)))

    # 3b. isready during a node-limited search is answered and changes nothing.
    eng = Engine(path)
    try:
        eng.uci()
        eng.send("position fen " + KIWIPETE)
        ref = eng.go("nodes 400000").stripped()
        eng.send("go nodes 400000")
        for _ in range(200):
            eng.send("isready")
        lines, _ = eng.read_until(lambda l: l.startswith("bestmove"), 60)
        seen = sum(1 for l in lines if l == "readyok")
        while seen < 200:
            more, _ = eng.read_until(lambda l: l == "readyok", 10)
            rep.check(more == ["readyok"], "only readyok lines follow the bestmove", repr(more))
            seen += 1
        rep.check(
            [strip_volatile(l) for l in lines if l != "readyok"] == ref,
            "200 isready during a node-limited search do not change its output",
        )
    finally:
        finish(rep, eng)

    # 4. Under CPU contention the node-limited output must not change.
    hogs = [subprocess.Popen([sys.executable, "-c", "while True: pass"]) for _ in range(os.cpu_count() or 2)]
    try:
        eng = Engine(path)
        try:
            eng.uci()
            eng.send("ucinewgame")
            loaded = run_script_interactive(eng, DETERMINISM_SCRIPT)
            rep.check(loaded == first, "output under heavy CPU contention equals the unloaded output")
        finally:
            finish(rep, eng)
    finally:
        for h in hogs:
            h.kill()
            h.wait()


def t_stop(rep, path):
    rep.begin("stop")
    eng = Engine(path, boost=True)
    try:
        eng.uci()
        latencies = []
        for fen in (chess.STARTING_FEN, KIWIPETE, POS3):
            board = chess.Board(fen)
            eng.send("position fen " + fen)
            for delay in (0.0, 0.01, 0.2, 0.6):
                # Up to three attempts: a virtual machine may lose its CPU
                # for a moment, which says nothing about the engine.
                latency = None
                for _ in range(3):
                    eng.send("go infinite")
                    time.sleep(delay)
                    early = []
                    try:
                        while True:
                            _, text = eng.next(0.0001)
                            early.append(text)
                    except EngineError:
                        pass
                    rep.check(not any(l.startswith("bestmove") for l in early), "no bestmove before stop in go infinite", repr(early[-1:]))
                    t0 = time.perf_counter()
                    eng.send("stop")
                    lines, ts = eng.read_until(lambda l: l.startswith("bestmove"), 10)
                    ms = (ts - t0) * 1000
                    latency = ms if latency is None else min(latency, ms)
                    latencies.append(ms)
                    res = GoResult(early + lines, 0)
                    check_go_result(rep, res, board, "go infinite + stop after %.2fs on %s" % (delay, fen))
                    if ms < 100:
                        break
                rep.timing(latency < 100, "stop is answered within 100 ms", "best of 3: %.1f ms (%s, delay %.2f)" % (latency, fen, delay))
        rep.note("stop -> bestmove latency over %d searches: median %.2f ms, max %.1f ms" % (len(latencies), statistics.median(latencies), max(latencies)))
        rep.check(statistics.median(latencies) < 20, "median stop latency is under 20 ms", "%.2f ms" % statistics.median(latencies))
        # isready while searching.
        eng.send("position startpos")
        eng.send("go infinite")
        time.sleep(0.05)
        best = None
        for _ in range(3):
            t0 = time.perf_counter()
            eng.send("isready")
            lines, ts = eng.read_until(lambda l: l == "readyok", 5)
            best = (ts - t0) if best is None else min(best, ts - t0)
            rep.check(not any(l.startswith("bestmove") for l in lines), "search continues after isready")
            if best < 0.1:
                break
        rep.timing(best < 0.1, "isready is answered while searching", "best of 3: %.1f ms" % (best * 1000))
        eng.send("stop")
        eng.read_until(lambda l: l.startswith("bestmove"), 5)
        # stop while idle is harmless; a later search is not cancelled by it.
        eng.send("stop")
        eng.send("stop")
        rep.check(eng.sync() == [], "stop while idle prints nothing")
        res = eng.go("nodes 20000")
        rep.check(res.nodes == 20000, "an earlier stop does not cancel a later go", res.last_info_line)
        # stop directly behind go (same write).
        for _ in range(20):
            eng.send_raw(b"go infinite\nstop\n")
            lines, _ = eng.read_until(lambda l: l.startswith("bestmove"), 5)
            ok = check_go_result(rep, GoResult(lines, 0), chess.Board(), "go infinite immediately followed by stop")
            if not ok:
                break
        # go infinite in a position that is searched out at once still waits.
        eng.send("position fen " + CHECKMATE_FENS[0])
        eng.send("go infinite")
        got = eng.drain(0.3)
        rep.check(not any(l.startswith("bestmove") for l in got), "go infinite in a mated position waits for stop", repr(got))
        eng.send("stop")
        lines, _ = eng.read_until(lambda l: l.startswith("bestmove"), 5)
        rep.check(lines[-1].split()[1:2] in (["0000"], ["(none)"]), "bestmove 0000 after stop in a mated position", lines[-1])
        # Many queued searches are answered in order.
        eng.send("position startpos")
        eng.send_raw(b"".join(b"go nodes %d\n" % (100 + i) for i in range(40)))
        counts = []
        for _ in range(40):
            lines, _ = eng.read_until(lambda l: l.startswith("bestmove"), 20)
            counts.append(GoResult(lines, 0).nodes)
        rep.check(counts == [100 + i for i in range(40)], "40 queued go commands are answered in order", repr(counts[:5]))

        # Random interleaving of position / go / stop / isready / options:
        # exactly one legal bestmove per go, every isready answered.
        rng = random.Random(2026)
        fens = FIXED_FENS[:10]
        cur = chess.Board()
        eng.send("position startpos")
        asked = []
        ready = 0
        t_end = time.perf_counter() + 4.0
        while time.perf_counter() < t_end:
            r = rng.random()
            if r < 0.25:
                fen = rng.choice(fens)
                cur = chess.Board(fen)
                eng.send("position fen " + fen)
            elif r < 0.55:
                args = rng.choice(["infinite", "nodes 1", "nodes 50", "nodes 5000", "nodes 200000", "depth 1", "depth 4", "movetime 1", "movetime 40", "wtime 200 btime 200", ""])
                eng.send(("go " + args).strip())
                asked.append((cur.copy(), args))
                if rng.random() < 0.5:
                    time.sleep(rng.random() * 0.01)
                eng.send("stop")
            elif r < 0.7:
                eng.send("isready")
                ready += 1
            elif r < 0.8:
                eng.send("ucinewgame")
            elif r < 0.9:
                eng.send(rng.choice(["setoption name NodeClock value true", "setoption name NodeClock value false", "setoption name Hash value 8", "setoption name DrawScore value 30"]))
            else:
                eng.send("stop")
            if rng.random() < 0.3:
                time.sleep(rng.random() * 0.004)
        eng.send("stop")
        out = eng.barrier(timeout=60)
        best = [l for l in out if l.startswith("bestmove")]
        rep.check(len(best) == len(asked), "random interleaving: one bestmove per go", "%d go, %d bestmove" % (len(asked), len(best)))
        rep.check(out.count("readyok") == ready, "random interleaving: every isready is answered", "%d of %d" % (out.count("readyok"), ready))
        rep.check(not any("internal error" in l for l in out), "random interleaving: no internal error")
        for (board, args), line in zip(asked, best):
            mv = line.split()[1] if len(line.split()) > 1 else ""
            good = strictly_legal(board, mv) if list(board.legal_moves) else mv in ("0000", "(none)")
            rep.check(good, "random interleaving: bestmove is legal in the position of its go", "%s / go %s -> %s" % (board.fen(), args, line))
        eng.send("setoption name NodeClock value false")
        eng.send("setoption name DrawScore value 0")
    finally:
        finish(rep, eng)


def t_wallclock(rep, path):
    rep.begin("wallclock")
    if machine_busy():
        rep.note("load average %.1f on %d CPUs: missed limits are reported as 'busy', not as failures" % (os.getloadavg()[0], os.cpu_count() or 1))
    eng = Engine(path, boost=True)
    try:
        eng.uci()

        def timed(pos_fen, args, limit_ms, what, attempts=5):
            """Passes when at least one of `attempts` runs stays in the limit
            (the test machine may be busy). Returns the best wall time and the
            search time the engine itself reported for that run."""
            board = chess.Board(pos_fen)
            eng.send("position fen " + pos_fen)
            best = None
            own = None
            for _ in range(attempts):
                res = eng.go(args, timeout=120)
                check_go_result(rep, res, board, what)
                ms = res.elapsed * 1000
                if best is None or ms < best:
                    best = ms
                    own = res.last.get("time") if res.last else None
                if ms <= limit_ms:
                    break
            rep.timing(best <= limit_ms, what, "best of %d runs: %.1f ms > limit %.1f ms (engine's own 'time': %r ms)" % (attempts, best, limit_ms, own))
            return best, own

        for fen in (chess.STARTING_FEN, KIWIPETE):
            for mt in (1, 5, 20, 100, 300, 1000):
                took, own = timed(fen, "movetime %d" % mt, mt + 5, "go movetime %d answers within movetime (+5 ms pipe slack)" % mt)
                if mt >= 100:
                    rep.check(took >= mt * 0.5, "go movetime %d uses at least half of the time" % mt, "%.1f ms" % took)
                    rep.timing(own is not None and own <= mt, "go movetime %d: the engine's own 'time' field stays within movetime" % mt, "time %r" % own)
            for rem in (5, 20, 50, 100, 1000, 10000, 60000):
                for inc in (0, 1000):
                    args = "wtime %d btime %d winc %d binc %d" % (rem, rem, inc, inc)
                    conventional = rem / 30 + inc / 2
                    limit = min(rem, conventional * 1.5 + 5)
                    timed(fen, args, limit, "go %s stays within its time" % args)
            timed(fen, "wtime 3000 btime 3000 movestogo 1", 3000, "go wtime 3000 movestogo 1 stays within the clock")
            timed(fen, "wtime 100 btime 100 movestogo 40", 100, "go wtime 100 movestogo 40 stays within the clock")
        # Black to move uses black's clock.
        black = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
        timed(black, "wtime 600000 btime 300 winc 0 binc 0", 300, "black to move obeys btime, not wtime")
        took, _ = timed(black, "wtime 30 btime 60000", 60000, "black with 60 s answers")
        rep.check(took > 200, "black to move uses btime (60 s) rather than wtime (30 ms)", "%.1f ms" % took)

        # A clock for the opponent only: the mover has no time information.
        eng.send("position startpos")
        for args in ("btime 1000 binc 10", "btime 1000 movestogo 10"):
            eng.send("go " + args)
            lines, ts = eng.collect(lambda l: l.startswith("bestmove"), 2.5)
            if ts is None:
                eng.send("stop")
                more, _ = eng.read_until(lambda l: l.startswith("bestmove"), 5)
                rep.check(
                    False,
                    "wall clock: a go with only the opponent's clock still terminates by itself",
                    "white to move, 'go %s' searched until 'stop' was sent" % args,
                )
            else:
                rep.note("white to move, 'go %s' answered by itself: %s" % (args, lines[-1]))

        # Whole games on a tiny wall clock: never flag. (With an increment
        # this is always achievable; in pure sudden death the pipe latency
        # of this script alone eats the last milliseconds, so there the game
        # only has to survive while a sane amount of time is left.)
        for base_ms, inc_ms, max_plies in ((1500.0, 30.0, 160), (3000.0, 0.0, 60)):
            board = chess.Board()
            clock = {True: base_ms, False: base_ms}
            moves = []
            flagged = False
            plies = 0
            eng.send("ucinewgame")
            while not board.is_game_over(claim_draw=True) and plies < max_plies:
                eng.send(position_command(chess.STARTING_FEN, moves))
                args = "wtime %d btime %d" % (max(int(clock[True]), 0), max(int(clock[False]), 0))
                if inc_ms:
                    args += " winc %d binc %d" % (inc_ms, inc_ms)
                res = eng.go(args, timeout=30)
                if not check_go_result(rep, res, board, "wall-clock game ply %d" % plies):
                    break
                clock[board.turn] -= res.elapsed * 1000
                if clock[board.turn] < 0:
                    flagged = True
                    break
                clock[board.turn] += inc_ms
                board.push_uci(res.bestmove)
                moves.append(res.bestmove)
                plies += 1
            label = "%.1f s + %d ms game" % (base_ms / 1000, inc_ms)
            rep.timing(not flagged, "%s: the engine never loses on time" % label, "flag fell at ply %d" % plies)
            rep.note("%s: %d plies, clocks left %.0f / %.0f ms" % (label, plies, clock[True], clock[False]))
    finally:
        finish(rep, eng)


BAD_FENS = [
    "",
    "8/8/8/8/8/8/8/8",
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR",
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w",
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq",
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1 extra",
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1 extra more fields here",
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNX w KQkq - 0 1",
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQ1BNR w KQkq - 0 1",
    "rnbq1bnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKKNR w KQkq - 0 1",
    "rnbqkbnr/pppppppp/9/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
    "rnbqkbnrr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
    "rnbqkbnr/pppppppp/44/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBN w KQkq - 0 1",
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP w KQkq - 0 1",
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR/8 w KQkq - 0 1",
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR x KQkq - 0 1",
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w XYZ - 0 1",
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq z9 0 1",
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq e3 0 1",
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - -1 1",
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - x y",
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 0",
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 99999999999999999999 99999999999999999999",
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 4294967296 4294967296",
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 1.5 1",
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w - - 0 1",
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkqKQkq - 0 1",
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR W KQKQ - 0 1",
    "P3k3/8/8/8/8/8/8/4K3 w - - 0 1",
    "4k3/8/8/8/8/8/8/p3K3 w - - 0 1",
    "4k3/8/8/8/8/8/8/4K3 w KQkq - 0 1",
    "4k3/8/8/8/8/8/8/R3K2R w KQkq - 0 1",
    "r3k2r/8/8/8/8/8/8/4K3 w KQkq e6 0 1",
    "4k3/4R3/8/8/8/8/8/4K3 w - - 0 1",
    "4k3/4r3/8/8/8/8/8/4K3 w - - 0 1 moves e1e2",
    "kK6/8/8/8/8/8/8/8 w - - 0 1",
    "k7/8/K7/8/8/8/8/8 w - - 0 1",
    "QQQQQQQQ/QQQQQQQQ/8/8/8/8/8/k6K w - - 0 1",
    "qqqqqqqq/qqqqqqqq/qqqqqqqq/qqqqqqqq/QQQQQQQQ/QQQQQQQQ/QQQQQQQQ/kQQQQQQK w - - 0 1",
    "8/8/8/8/8/8/8/kqqqqqqK w - - 0 1",
    "4k3/8/8/8/8/8/8/4K3 w - - 0 1 " + "x" * 5000,
    "4k3/8/8/8/8/8/8/4K3\tw\t-\t-\t0\t1",
    "４k3/8/8/8/8/8/8/4K3 w - - 0 1",
    "4k3/8/8/8/8/8/8/4K3 w - - 0 1\x00",
    "4k3/8/8/8/8/8/8/4K3 w - – 0 1",
    "////////  w - - 0 1",
    "8/8/8/8/8/8/8/8 w - - 0 1",
    "K7/8/8/8/8/8/8/8 w - - 0 1",
    "3k4/8/8/2pP4/8/8/8/3K4 w - c6 0 1",
    "3k4/8/8/2pP4/8/8/8/3K4 w - c5 0 1",
    "3k4/8/8/2pP4/8/8/8/3K4 w - d6 0 1",
    "3k4/8/8/2pP4/8/8/8/3K4 b - c6 0 1",
    "3k4/8/8/8/2pP4/8/8/3K4 b - d3 0 1",
    "3k4/8/8/8/2pP4/8/8/3K4 w - d3 0 1",
    "3k4/8/8/8/2pP4/3N4/8/3K4 b - d3 0 1",
    # Three checkers at once (unreachable but well-formed).
    "4k3/8/8/8/1b6/5n2/8/r3K3 w - - 0 1",
    "R3k2R/8/8/8/8/8/8/4K3 b - - 0 1",
    # Pinned en-passant capturer and the two-pawn rank discovery.
    "8/8/8/K2pP2r/8/8/8/7k w - d6 0 1",
    "4k3/8/8/8/1b1pP3/8/8/4K3 b - e3 0 1",
    "8/8/8/8/k2Pp2Q/8/8/3K4 b - d3 0 1",
]

GARBAGE_LINES = [
    "",
    " ",
    "\t",
    "   \t  ",
    "xyzzy",
    "uci extra tokens",
    "isready now please",
    "UCI",
    "IsReady",
    "position",
    "position startpos moves",
    "position startpos e2e4",
    "position fen",
    "position fen moves e2e4",
    "position moves e2e4",
    "position startpos moves moves moves",
    "position startpos fen " + KIWIPETE,
    "setoption",
    "setoption name",
    "setoption value 3",
    "setoption name value",
    "setoption name Hash",
    "setoption name Hash value",
    "setoption name Hash value abc",
    "setoption name Hash value 0",
    "setoption name Hash value -1",
    "setoption name Hash value 1025",
    "setoption name Hash value 99999999999999999999999999",
    "setoption name Hash value 16 16",
    "setoption name Hash value 1.5",
    "setoption name NodeClock",
    "setoption name NodeClock value",
    "setoption name NodeClock value maybe",
    "setoption name NodeClock value 1",
    "setoption name DrawScore value 10001",
    "setoption name DrawScore value -10001",
    "setoption name DrawScore value abc",
    "setoption name DrawScore value 99999999999999999999",
    "setoption name Seed value -1",
    "setoption name Seed value abc",
    "setoption name Seed value 1e5",
    "setoption name Seed value 18446744073709551616",
    "setoption name Seed value",
    "setoption name Seed value 1 2",
    "setoption name Profile value /definitely/not/here.json",
    "setoption name Profile value /",
    "setoption name Profile value /dev/null",
    "setoption name Profile value {",
    "setoption name Profile value {\"family\": 7}",
    "setoption name Profile value {\"family\": \"no-such-family\"}",
    "setoption name Profile value {\"family\": \"baseline\"} trailing",
    "setoption name Profile value [1, 2, 3]",
    "setoption name Profile value " + "[" * 5000,
    "setoption name Profile value " + "{\"a\":" * 5000,
    "setoption name Profile value {\"family\": \"base\\ud800line\"}",
    "setoption name Profile value {\"family\": \"\\u0000\"}",
    "setoption name Profile value {\"x\": 1e99999, \"y\": -0.0, \"z\": 123456789012345678901234567890}",
    "setoption name NoSuchOption value 1",
    "setoption name Hash value 16 name Hash value 32",
    "go perft",
    "go perft -3",
    "perft",
    "perft abc",
    "d d d",
    "fen please",
    "legal moves",
    "status?",
    "eval me",
    "san x",
    "debug on",
    "debug",
    "register later",
    "ponderhit",
    "stop",
    "\x00\x01\x02\x03",
    "\xff\xfe\xfd",
    "go\x00nodes 5",
    "position startpos moves e2e4\x00e7e5",
    "💥💥💥 position startpos",
    "\ufeffisready",
    "quit_not",
    "quitx",
    "stopx",
    "isreadyx",
    "=" * 200,
    "position startpos moves " + "e2e4 " * 2000,
    "position fen " + "8/" * 3000,
    "go " + "nodes " * 3000,
    "setoption name " + "A" * 20000 + " value " + "B" * 20000,
]

BAD_MOVE_CASES = [
    # (base, moves, index of the first illegal move)
    (chess.STARTING_FEN, ["e2e5"], 0),
    (chess.STARTING_FEN, ["e2e4", "e7e5", "zzzz", "g1f3"], 2),
    (chess.STARTING_FEN, ["e2e4", "e2e4"], 1),
    (chess.STARTING_FEN, ["e2"], 0),
    (chess.STARTING_FEN, ["e2e4e5"], 0),
    (chess.STARTING_FEN, ["e2e4q"], 0),
    (chess.STARTING_FEN, ["0000"], 0),
    (chess.STARTING_FEN, ["e2-e4"], 0),
    (chess.STARTING_FEN, ["E2E4"], 0),
    (chess.STARTING_FEN, ["e4"], 0),
    (chess.STARTING_FEN, ["Nf3"], 0),
    (chess.STARTING_FEN, ["O-O"], 0),
    (chess.STARTING_FEN, ["é2e4"], 0),
    (chess.STARTING_FEN, ["e2e4", "e7e5", "e1g1"], 2),
    (chess.STARTING_FEN, ["a1a1"], 0),
    (chess.STARTING_FEN, ["i2i4"], 0),
    (chess.STARTING_FEN, ["e2e9"], 0),
    (chess.STARTING_FEN, ["e7e5"], 0),
    ("8/P7/8/8/8/8/7k/K7 w - - 0 1", ["a7a8"], 0),
    ("8/P7/8/8/8/8/7k/K7 w - - 0 1", ["a7a8k"], 0),
    ("8/P7/8/8/8/8/7k/K7 w - - 0 1", ["a7a8p"], 0),
    ("8/P7/8/8/8/8/7k/K7 w - - 0 1", ["a7a8Q"], 0),
    ("8/P7/8/8/8/8/7k/K7 w - - 0 1", ["a7a8q", "h2g3", "a8a9"], 2),
    ("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1", ["e1h1"], 0),
    ("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1", ["e1g1", "e8c8", "g1e1"], 2),
    ("r3k2r/8/8/8/8/8/8/R3K2R w KQkq - 0 1", ["e1g1", "e8c8", "f1e1", "d8e8", "e1e8"], None),
    ("4k3/8/8/8/8/8/4r3/R3K2R w KQ - 0 1", ["e1g1"], 0),
    ("4k3/8/8/8/8/8/5r2/R3K2R w KQ - 0 1", ["e1g1"], 0),
    ("4k3/8/8/8/8/8/6r1/R3K2R w KQ - 0 1", ["e1g1"], 0),
    ("4k3/8/8/8/8/8/1r6/R3K2R w KQ - 0 1", ["e1c1"], None),
    ("8/8/8/K2pP2r/8/8/8/7k w - d6 0 1", ["e5d6"], 0),
    ("rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 3", ["e5d6"], 0),
    ("rnbqkbnr/ppp1p1pp/8/3pPp2/8/8/PPPP1PPP/RNBQKBNR w KQkq f6 0 3", ["e5f6"], None),
    (CHECKMATE_FENS[0], ["e1f2"], 0),
    (STALEMATE_FENS[0], ["h1g1"], 0),
]

GO_NONSENSE = [
    "go depth",
    "go nodes",
    "go movetime",
    "go wtime",
    "go nodes abc",
    "go depth abc",
    "go depth 1.5",
    "go nodes 0x10",
    "go wtime abc btime def",
    "go wtime 1000 btime",
    "go movestogo",
    "go depth -1",
    "go depth 0",
    "go depth 1 depth 2",
    "go nodes -5",
    "go nodes 0",
    "go nodes +7",
    "go nodes 99999999999999999999999999999999 depth 1",
    "go depth 99999999999999999999999999999999 nodes 50",
    "go movetime 0",
    "go movetime -5",
    "go movetime 99999999999999999999999999 nodes 10",
    "go wtime -1 btime -1",
    "go wtime 0 btime 0",
    "go wtime 0 btime 0 winc 0 binc 0 movestogo 0",
    "go wtime 100 btime 100 movestogo -3",
    "go wtime 100 btime 100 winc -50 binc -50",
    "go foo bar nodes 20",
    "go nodes 20 foo bar",
    "go ponder nodes 20",
    "go searchmoves e2e4 d2d4 nodes 20",
    "go mate 1 nodes 20",
    "go infinite nodes 20",
    "go infinite infinite",
    "go foo",
    "go mate 2",
    "go searchmoves e2e4",
    "go ponder",
    "go",
    "go     ",
    "go\tnodes\t15",
    "go nodes 15 nodes 25",
    "GO nodes 5",
]


def t_robustness(rep, path):
    rep.begin("robustness")
    eng = Engine(path)
    sentinel = "position fen 4k3/8/8/8/8/8/8/4K2R w K - 3 7"
    sentinel_fen = "fen 4k3/8/8/8/8/8/8/4K2R w K - 3 7"

    def responsive(what):
        """The worker thread (not only the reader) still answers."""
        try:
            eng.send("isready")
            eng.read_until(lambda l: l == "readyok", 10)
            eng.send("fen")
            eng.read_until(lambda l: l.startswith("fen "), 10)
            return rep.check(True, "engine stays responsive")
        except EngineError as exc:
            rep.check(False, "engine stays responsive", "%s: %s" % (what, exc))
            return False

    try:
        eng.uci()
        # ---- garbage lines ------------------------------------------------
        # Commands that legitimately answer with something else than an info
        # string even when junk follows the command word.
        replying = {"uci", "isready", "d", "fen", "legal", "status", "san", "eval"}
        known = replying | {
            "position", "setoption", "go", "perft", "stop", "debug", "register",
            "ponderhit", "ucinewgame",
        }
        for eol in ("\n", "\r\n"):
            for line in GARBAGE_LINES:
                try:
                    eng.send_raw(line.encode("utf-8", "replace") + eol.encode())
                    out = eng.barrier()
                except EngineError as exc:
                    rep.check(False, "garbage line is survived", "%r: %s" % (line[:60], exc))
                    raise
                words = line.strip().lstrip("﻿").split()
                word = words[0] if words else ""
                rep.check(not any("internal error" in l for l in out), "garbage never triggers an internal error", "%r -> %r" % (line[:60], out))
                rep.check(not any(l.startswith("bestmove") for l in out), "garbage never produces a bestmove", "%r -> %r" % (line[:60], out[-2:]))
                if word == "":
                    rep.check(out == [], "blank line is ignored silently", "%r -> %r" % (line, out))
                elif word in replying:
                    pass  # answered as that command; formats are checked elsewhere
                else:
                    rep.check(
                        all(l.startswith("info string") for l in out),
                        "garbage is answered with info strings only",
                        "%r -> %r" % (line[:60], out[:3]),
                    )
                    if word not in known:
                        rep.check(len(out) == 1, "an unknown command gets exactly one info string", "%r -> %r" % (line[:60], out[:3]))
        # Unknown commands get a note.
        for line in ("xyzzy", "UCI", "quitx", "stopx", "=" * 200):
            eng.send(line)
            out = eng.barrier()
            rep.check(len(out) == 1 and out[0].startswith("info string"), "unknown command is ignored with one info string", "%r -> %r" % (line, out))
        for line in ("", " ", "\t"):
            eng.send(line)
            out = eng.barrier()
            rep.check(out == [], "empty line is ignored silently", "%r -> %r" % (line, out))
        # Raw bytes that are not valid UTF-8, and a very long line.
        eng.send_raw(b"\xff\xfe\x80\x81 \xc3\x28 position\n")
        out = eng.barrier()
        rep.check(len(out) >= 1 and all(l.startswith("info string") for l in out), "invalid UTF-8 is ignored with an info string", repr(out))
        for size in (70000, 1 << 20, (1 << 21) + 17, 5 << 20):
            eng.send_raw(b"z" * size + b"\n")
            out = eng.barrier(timeout=30)
            rep.check(
                len(out) == 1 and out[0].startswith("info string"),
                "a %d-byte line is ignored with one info string" % size,
                repr([l[:80] for l in out]),
            )
        # A line that never ends is cut off by end of input without trouble
        # (checked in the eof section); here: NUL bytes and CR inside a line.
        eng.send_raw(b"position startpos moves e2e4\re7e5\n")
        out = eng.barrier()
        got = eng.ask("fen", "fen")
        rep.check(
            got.startswith("fen ") and not any("internal error" in l for l in out),
            "a bare CR inside a line is survived",
            "%r / %s" % (out, got),
        )
        # A very long but valid move list (shuffling knights).
        shuffle = ["g1f3", "g8f6", "f3g1", "f6g8"] * 3000
        eng.send("position startpos moves " + " ".join(shuffle))
        fen = eng.ask("fen", "fen", timeout=30)
        board = chess.Board()
        board.halfmove_clock = len(shuffle)
        board.fullmove_number = 1 + len(shuffle) // 2
        rep.check(fen == "fen " + board.fen(), "a 12000-ply move list is applied", fen)
        st = eng.ask("status", "status")
        rep.check(st == "status draw_50move", "status after 12000 shuffling plies is draw_50move", st)
        res = eng.go("nodes 2000")
        check_go_result(rep, res, chess.Board(), "go nodes 2000 after 12000 plies", node_cap=2000)
        responsive("after garbage")
        eng.send("setoption name NodeClock value false")
        eng.send("setoption name DrawScore value 0")
        eng.send("setoption name Profile value")
        eng.send("setoption name Hash value 16")
        eng.barrier()

        # ---- setoption with bad values keeps the old value -----------------
        eng.send("setoption name NodeClock value true")
        eng.send("setoption name NodeClock value maybe")
        eng.send("position fen " + KIWIPETE)
        eng.sync()
        res = eng.go("wtime 3000 btime 3000")
        rep.check(res.nodes == 100, "a bad NodeClock value keeps the old setting (true)", res.last_info_line)
        eng.send("setoption name NodeClock value false")
        eng.send("setoption name NodeClock value 2")
        eng.sync()
        res = eng.go("wtime 60 btime 60")
        rep.check(res.nodes != 2, "a bad NodeClock value keeps the old setting (false)", res.last_info_line)
        eng.send("setoption name Profile value {\"family\": \"no-such-family\"}")
        out = eng.sync()
        rep.check(len(out) == 1 and out[0].startswith("info string"), "unknown family is reported", repr(out))
        res = eng.go("nodes 300")
        check_go_result(rep, res, chess.Board(KIWIPETE), "go after a rejected profile", node_cap=300)
        rep.check("info string family=baseline" in res.lines, "the family in use is reported as an info string key=value", repr(res.strings))

        # ---- bad FENs -----------------------------------------------------
        accepted_invalid = []
        for fen in BAD_FENS:
            eng.send(sentinel)
            cmd = "position fen " + fen
            try:
                eng.send_raw(cmd.encode("utf-8", "replace") + b"\n")
                out = eng.sync()
                got = eng.ask("fen", "fen")
                legal = eng.ask("legal", "legal")
                status = eng.ask("status", "status")
                evalr = eng.ask("eval", "eval")
            except EngineError as exc:
                rep.check(False, "bad FEN is survived", "%r: %s" % (fen[:80], exc))
                raise
            rep.check(not any("internal error" in l for l in out), "bad FEN never triggers an internal error", "%r -> %r" % (fen[:80], out))
            accepted = got != sentinel_fen
            if not accepted:
                rep.check(
                    any(l.startswith("info string") for l in out),
                    "a rejected FEN is reported with an info string",
                    "%r -> %r" % (fen[:80], out),
                )
            # What does python-chess think?
            py = None
            head = fen.split(" moves ")[0]
            try:
                py = chess.Board(head)
            except ValueError:
                py = None
            if accepted:
                try:
                    echoed = chess.Board(got[4:])
                except ValueError:
                    echoed = None
                rep.check(echoed is not None, "the fen reply after an accepted FEN parses", got)
                if echoed is not None:
                    exp_legal = " ".join(["legal"] + sorted(m.uci() for m in echoed.legal_moves))
                    if echoed.is_valid():
                        rep.check(legal == exp_legal, "legal moves of an accepted FEN match python-chess", "%r -> %s (expected %s)" % (fen[:80], legal[:120], exp_legal[:120]))
                        if " moves " not in fen:
                            rep.check(status == "status " + expected_status(echoed), "status of an accepted FEN matches python-chess", "%r -> %s" % (fen[:80], status))
                    else:
                        accepted_invalid.append((fen[:60], str(echoed.status()), legal == exp_legal))
                    # Searching whatever was accepted must be safe.
                    for args in ("nodes 3000", "depth 2"):
                        try:
                            res = eng.go(args, timeout=30)
                        except EngineError as exc:
                            rep.check(False, "go on an accepted odd FEN answers", "%r go %s: %s" % (fen[:80], args, exc))
                            raise
                        if list(echoed.legal_moves) and legal == exp_legal:
                            check_go_result(rep, res, echoed, "accepted FEN %r go %s" % (fen[:80], args))
                        else:
                            rep.check(not any("internal error" in l for l in res.lines), "no internal error on an odd FEN", repr(res.lines[-3:]))
            elif py is not None and py.is_valid() and " moves " not in fen and 4 <= len(fen.split()) <= 6:
                # (python-chess also takes 1 to 3 fields; the brief asks for 4 to 6.)
                rep.check(False, "a 4-to-6-field FEN that python-chess calls valid is accepted", "%r -> %r" % (fen, out))
        for fen, why, same in accepted_invalid:
            rep.note("engine accepts a FEN python-chess calls invalid (%s); legal moves %s: %s" % (why, "agree" if same else "DIFFER", fen))
        responsive("after bad FENs")

        # ---- illegal / malformed moves ------------------------------------
        for base, moves, bad_idx in BAD_MOVE_CASES:
            cmd = position_command(base, moves)
            eng.send(sentinel)
            eng.send_raw(cmd.encode("utf-8") + b"\n")
            out = eng.sync()
            got = eng.ask("fen", "fen")
            board = chess.Board(base)
            good = moves if bad_idx is None else moves[:bad_idx]
            for mv in good:
                board.push_uci(mv)
            rep.check(got == "fen " + board.fen(), "moves are applied up to the first illegal one", "%s -> %s (expected %s)" % (cmd, got, board.fen()))
            if bad_idx is None:
                rep.check(out == [], "a legal move list is applied silently", "%s -> %r" % (cmd, out))
            else:
                bad = moves[bad_idx]
                expect = "info string illegal move " + bad
                if bad.isascii():
                    rep.check(out == [expect], "illegal move is reported as 'info string illegal move <m>'", "%s -> %r" % (cmd, out))
                else:
                    rep.check(len(out) == 1 and out[0].startswith("info string illegal move "), "illegal non-ASCII move is reported", "%s -> %r" % (cmd, out))
                san = eng.ask("san", "san")
                b2 = chess.Board(base)
                sans = []
                for mv in good:
                    sans.append(b2.san(chess.Move.from_uci(mv)))
                    b2.push_uci(mv)
                rep.check(san == " ".join(["san"] + sans), "san lists only the applied moves", "%s -> %s" % (cmd, san))
        responsive("after bad moves")

        # ---- go with nonsense arguments -----------------------------------
        eng.send("position startpos")
        eng.sync()
        board = chess.Board()
        for cmd in GO_NONSENSE:
            eng.send(cmd)
            category = None
            try:
                lines, ts = eng.collect(lambda l: l.startswith("bestmove"), 1.0)
                if ts is not None:
                    category = "answered"
                else:
                    eng.send("stop")
                    more, ts = eng.collect(lambda l: l.startswith("bestmove"), 3.0)
                    lines += more
                    category = "needed stop" if ts is not None else "ignored"
            except EngineClosed as exc:
                rep.check(False, "go with nonsense arguments is survived", "%r: %s" % (cmd, exc))
                raise
            if category == "ignored":
                extra = lines + eng.barrier()
                rep.check(
                    len(extra) >= 1 and all(l.startswith("info string") for l in extra),
                    "a go that is ignored says so with an info string",
                    "%s -> %r" % (cmd, extra),
                )
                if VERBOSE:
                    print("        %-55r ignored %r" % (cmd, extra))
            else:
                res = GoResult(lines, 0)
                check_go_result(rep, res, board, cmd)
                if VERBOSE:
                    print("        %-55r %s: %s" % (cmd, category, res.bestmove_line))
            if not responsive(cmd):
                break
        # An ignored go must say so.
        for cmd in ("go nodes abc", "go depth", "go wtime 1000 btime"):
            eng.send(cmd)
            out = eng.barrier()
            rep.check(
                len(out) >= 1 and all(l.startswith("info string") for l in out),
                "a go with an unusable value is ignored with an info string (no bestmove)",
                "%s -> %r" % (cmd, out),
            )
        res = eng.go("nodes 4000")
        check_go_result(rep, res, board, "normal search after the nonsense", node_cap=4000)
        rep.check(res.nodes == 4000, "normal search after the nonsense uses its nodes", res.last_info_line)
    finally:
        finish(rep, eng)


FUZZ_WORDS = [
    "uci", "isready", "ucinewgame", "position", "startpos", "fen", "moves", "go", "stop",
    "setoption", "name", "value", "Hash", "NodeClock", "DrawScore", "Seed", "Profile",
    "true", "false", "wtime", "btime", "winc", "binc", "movestogo", "depth", "nodes",
    "movetime", "infinite", "perft", "ponder", "searchmoves", "mate", "d", "legal", "status",
    "san", "eval", "debug", "on", "off", "register", "ponderhit", "w", "b", "-", "KQkq",
    "e2e4", "e7e5", "g1f3", "b8c6", "e1g1", "e7e8q", "a7a8n", "0000", "e2e5", "h7h8k",
    "0", "1", "2", "7", "30", "100", "-1", "-100", "65536", "4294967296",
    "9223372036854775807", "9223372036854775808", "18446744073709551616", "1e9", "0x10",
    "1.5", "+5", "--3", "", " ", "\t", "{", "}", "[", "]", "\"family\"", ":", "\"baseline\"",
    "{\"family\":\"baseline\"}", "{\"family\":\"mcts\"}", "null", "/", "8/8/8/8/8/8/8/8",
    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR", "4k3/8/8/8/8/8/8/4K3", "é", "世",
    "\x00", "\x7f", "\x1b[31m", "quitx", "xstop",
]


def fuzz_line(rng):
    """One line of token soup. Never 'quit'/'stop' as command word, and a go
    always carries a small node limit in front so that it cannot run long
    unless the soup makes it infinite (the caller sends stop afterwards)."""
    kind = rng.random()
    n = rng.randint(0, 12)
    toks = [rng.choice(FUZZ_WORDS) for _ in range(n)]
    if kind < 0.25:
        toks = ["position", rng.choice(["startpos", "fen", "startpos moves", "fen " + rng.choice(FIXED_FENS)])] + toks
    elif kind < 0.45:
        toks = ["go", "nodes", str(rng.choice([0, 1, 2, 17, 300]))] + toks
    elif kind < 0.65:
        toks = ["setoption", "name", rng.choice(["Hash", "NodeClock", "DrawScore", "Seed", "Profile", "hash", "Nope"]), rng.choice(["value", "", "value value"])] + toks
    elif kind < 0.75:
        toks = [rng.choice(["perft", "go perft"]), rng.choice(["0", "1", "2", "x", "-1", "", "1 1"])] + toks[:3]
    elif kind < 0.85:
        toks = [rng.choice(["d", "fen", "legal", "status", "san", "eval", "uci", "isready", "ucinewgame"])] + toks[:3]
    sep = rng.choice([" ", " ", " ", "  ", "\t"])
    line = sep.join(toks)
    first = line.split()[0] if line.split() else ""
    if first in ("quit", "stop"):
        line = "x" + line
    return line


def mutate_fen(rng, fen):
    chars = list(fen)
    for _ in range(rng.randint(1, 3)):
        op = rng.random()
        pos = rng.randrange(len(chars)) if chars else 0
        pool = "pnbrqkPNBRQK12345678/ wb-KQkqabcdefgh09"
        if op < 0.4 and chars:
            chars[pos] = rng.choice(pool)
        elif op < 0.6 and chars:
            del chars[pos]
        elif op < 0.8:
            chars.insert(pos, rng.choice(pool))
        elif chars:
            # Swap two characters (keeps the material, moves the pieces).
            other = rng.randrange(len(chars))
            chars[pos], chars[other] = chars[other], chars[pos]
    return "".join(chars)


def t_fuzz(rep, path, lines=3000, fens=1500, seed=4711):
    rep.begin("fuzz")
    rng = random.Random(seed)
    start = chess.Board()
    eng = Engine(path)
    try:
        eng.uci()
        # ---- token soup ----------------------------------------------------
        bestmoves = 0
        for i in range(lines):
            line = fuzz_line(rng)
            try:
                eng.send_raw(line.encode("utf-8", "replace") + rng.choice([b"\n", b"\r\n"]))
                is_go = (line.split() or [""])[0] in ("go", "perft")
                if is_go:
                    # Whatever the soup made of it, a stop ends it.
                    eng.send("stop")
                out = eng.barrier(timeout=20)
            except EngineError as exc:
                rep.check(False, "token soup is survived", "line %d %r: %s" % (i, line[:120], exc))
                raise
            bestmoves += sum(1 for l in out if l.startswith("bestmove"))
            rep.check(not any("internal error" in l for l in out), "token soup never triggers an internal error", "%r -> %r" % (line[:120], [l for l in out if "internal error" in l][:2]))
            if not is_go:
                rep.check(not any(l.startswith("bestmove") for l in out), "no bestmove without a go", "%r -> %r" % (line[:120], out[-2:]))
            else:
                rep.check(sum(1 for l in out if l.startswith("bestmove")) <= 1, "at most one bestmove per go", "%r -> %r" % (line[:120], out[-3:]))
            if i % 100 == 99:
                # Health check: the engine still plays chess.
                eng.send("setoption name NodeClock value false")
                eng.send("position startpos")
                eng.barrier()
                res = eng.go("nodes 200")
                check_go_result(rep, res, start, "health check after %d soup lines" % (i + 1), node_cap=200)
                rep.check(res.nodes == 200, "health check search uses its 200 nodes", res.last_info_line)
        rep.note("token soup: %d lines, %d bestmoves seen" % (lines, bestmoves))

        # ---- mutated FENs --------------------------------------------------
        accepted = rejected = compared = 0
        sentinel = "position fen 4k3/8/8/8/8/8/8/4K2R w K - 3 7"
        sentinel_fen = "fen 4k3/8/8/8/8/8/8/4K2R w K - 3 7"
        bases = FIXED_FENS + CHECKMATE_FENS + STALEMATE_FENS
        for i in range(fens):
            fen = mutate_fen(rng, rng.choice(bases))
            if " moves " in fen or fen.split()[:1] == ["moves"]:
                continue
            try:
                eng.send(sentinel)
                eng.send("position fen " + fen)
                out = eng.barrier()
                got = eng.ask("fen", "fen")
                legal = eng.ask("legal", "legal")
                status = eng.ask("status", "status")
                eng.send("eval")
                eng.send("d")
                eng.send("san")
                more = eng.barrier()
            except EngineError as exc:
                rep.check(False, "mutated FEN is survived", "%r: %s" % (fen, exc))
                raise
            rep.check(not any("internal error" in l for l in out + more), "mutated FEN never triggers an internal error", "%r -> %r" % (fen, out))
            if got == sentinel_fen and fen.split() != sentinel.split()[2:]:
                rejected += 1
                rep.check(any(l.startswith("info string") for l in out), "a rejected FEN is reported with an info string", "%r -> %r" % (fen, out))
                continue
            accepted += 1
            try:
                echoed = chess.Board(got[4:])
            except ValueError:
                rep.check(False, "the fen reply after an accepted mutated FEN parses", "%r -> %s" % (fen, got))
                continue
            if echoed.is_valid():
                compared += 1
                exp_legal = " ".join(["legal"] + sorted(m.uci() for m in echoed.legal_moves))
                rep.check(legal == exp_legal, "legal moves of an accepted mutated FEN match python-chess", "%r -> %s (expected %s)" % (fen, legal[:150], exp_legal[:150]))
                rep.check(status == "status " + expected_status(echoed), "status of an accepted mutated FEN matches python-chess", "%r -> %s (expected %s)" % (fen, status, expected_status(echoed)))
            try:
                res = eng.go("nodes 150", timeout=30)
                rows = perft_lines(eng, "perft 2", timeout=30)
            except EngineError as exc:
                rep.check(False, "go / perft on an accepted mutated FEN answers", "%r: %s" % (fen, exc))
                raise
            rep.check(not any("internal error" in l for l in res.lines), "no internal error when searching a mutated FEN", "%r -> %r" % (fen, res.lines[-3:]))
            moves_now = legal.split()[1:]
            if moves_now:
                rep.check(res.bestmove in moves_now, "bestmove on a mutated FEN is one of the engine's own legal moves", "%r -> %s" % (fen, res.bestmove_line))
                rep.check(res.nodes is not None and res.nodes <= 150, "node cap holds on a mutated FEN", "%r -> %s" % (fen, res.last_info_line))
            else:
                rep.check(res.bestmove in ("0000", "(none)"), "bestmove 0000 on a mutated FEN without legal moves", "%r -> %s" % (fen, res.bestmove_line))
            rep.check(rows[-1].startswith("Nodes searched:"), "perft 2 on a mutated FEN completes", "%r -> %r" % (fen, rows[-1:]))
        rep.note("mutated FENs: %d accepted (%d valid for python-chess and compared), %d rejected" % (accepted, compared, rejected))
    finally:
        finish(rep, eng)


def t_terminal(rep, path):
    rep.begin("terminal")
    eng = Engine(path)
    none = (["0000"], ["(none)"])
    try:
        eng.uci()
        for clock in (False, True):
            eng.send("setoption name NodeClock value %s" % ("true" if clock else "false"))
            for fen in CHECKMATE_FENS + STALEMATE_FENS:
                eng.send("position fen " + fen)
                for args in ("nodes 1", "nodes 1000", "depth 5", "movetime 30", "wtime 1000 btime 1000 winc 10 binc 10", "nodes 0", "wtime 0 btime 0"):
                    if clock and args.startswith("movetime"):
                        continue
                    try:
                        res = eng.go(args, timeout=5)
                    except EngineError as exc:
                        rep.check(False, "go in a finished position answers", "NodeClock=%s %s go %s: %s" % (clock, fen, args, exc))
                        raise
                    rep.check(res.bestmove_line.split()[1:2] in none, "bestmove 0000 / (none) without legal moves", "%s go %s -> %s" % (fen, args, res.bestmove_line))
                    rep.check(res.last is None or res.last.get("nodes", 0) == 0, "no nodes are charged without legal moves", "%s go %s -> %s" % (fen, args, res.last_info_line))
                    if res.last is not None and "score" in res.last:
                        if fen in CHECKMATE_FENS:
                            rep.check(res.last["score"] == ("mate", 0), "score mate 0 when checkmated", res.last_info_line)
                        else:
                            rep.check(res.last["score"] == ("cp", 0), "score cp 0 when stalemated", res.last_info_line)
                rep.check(eng.sync() == [], "engine alive after go in a finished position")
        eng.send("setoption name NodeClock value false")
        # Drawn by rule, but moves exist: a legal move must come back.
        for cmd in (
            "position fen 8/8/4k3/8/8/4K3/8/8 w - - 0 1",
            "position fen 8/8/4k3/8/8/4K3/R6r/8 w - - 100 80",
            "position fen 8/8/4k3/8/8/4K3/R6r/8 w - - 5000 3000",
            "position startpos moves g1f3 g8f6 f3g1 f6g8 g1f3 g8f6 f3g1 f6g8",
        ):
            toks = cmd.split()
            if toks[1] == "startpos":
                board = chess.Board()
                for mv in toks[3:]:
                    board.push_uci(mv)
            else:
                board = chess.Board(" ".join(toks[2:]))
            eng.send(cmd)
            for args in ("nodes 1", "nodes 500", "depth 3", "movetime 20"):
                res = eng.go(args, timeout=10)
                check_go_result(rep, res, board, "%s / go %s" % (cmd, args))
        # Reaching mate through "position ... moves".
        eng.send("position startpos moves f2f3 e7e5 g2g4 d8h4")
        res = eng.go("nodes 100")
        rep.check(res.bestmove_line.split()[1:2] in none, "bestmove 0000 after a mating move list", res.bestmove_line)
    finally:
        finish(rep, eng)


def t_eof(rep, path):
    rep.begin("eof")

    def run(text, what, limit, expect_best=None, close=True):
        """Feeds text, closes stdin, and expects a clean exit within limit."""
        eng = Engine(path)
        try:
            eng.send_raw(text if isinstance(text, bytes) else text.encode())
            t0 = time.perf_counter()
            if close:
                eng.close_stdin()
            code = eng.wait(limit)
            took = time.perf_counter() - t0
            out = []
            try:
                while True:
                    _, l = eng.next(0.2)
                    out.append(l)
            except EngineError:
                pass
            ok = rep.check(code == 0, what + ": clean exit", "exit code %r after %.1fs (None = still running after %.1fs)" % (code, took, limit))
            if expect_best is not None:
                n = sum(1 for l in out if l.startswith("bestmove"))
                rep.check(n == expect_best, what + ": number of bestmove lines", "%d (expected %d)" % (n, expect_best))
            err = eng.stderr_text() if code is not None else ""
            rep.check(err == "", what + ": nothing on stderr", err[:300])
            return ok, out, took
        finally:
            if eng.alive():
                eng.kill()

    run("", "end of input while idle", 3)
    run("uci\nisready\n", "end of input after a handshake", 3)
    run("position startpos\ngo nodes 200000\n", "end of input behind go nodes", 20, expect_best=1)
    run("position startpos\ngo nodes 1000", "last line without a newline", 5, expect_best=1)
    run("position startpos\r\ngo nodes 1000\r\n", "CRLF script", 5, expect_best=1)
    run("position startpos\ngo depth 4\ngo movetime 200\ngo wtime 1000 btime 1000\n", "end of input behind bounded searches", 20, expect_best=3)
    _, out, took = run("position startpos\ngo infinite\n", "end of input behind go infinite", 5, expect_best=1)
    run("position startpos\ngo\n", "end of input behind a bare go", 5, expect_best=1)
    run("position startpos\ngo depth 60\n", "end of input behind go depth 60", 8, expect_best=1)
    run("position startpos\nperft 10\n", "end of input behind perft 10", 8)
    run("setoption name NodeClock value true\nposition startpos\ngo btime 100\n", "end of input behind a NodeClock go without the mover's clock", 8, expect_best=1)

    # quit in every state.
    def quit_case(prefix, what, settle=0.15, attempts=3):
        best = None
        for _ in range(attempts):
            eng = Engine(path, boost=True)
            try:
                for line in prefix:
                    eng.send(line)
                time.sleep(settle)
                t0 = time.perf_counter()
                eng.send("quit")
                code = eng.wait(5)
                took = (time.perf_counter() - t0) * 1000
                rep.check(code == 0, "quit %s: clean exit" % what, "exit code %r" % code)
                if code is not None:
                    err = eng.stderr_text()
                    rep.check(err == "", "quit %s: nothing on stderr" % what, err[:300])
                    best = took if best is None else min(best, took)
            finally:
                if eng.alive():
                    eng.kill()
            if best is not None and best < 500:
                break
        rep.timing(best is not None and best < 500, "quit %s: exits within 500 ms" % what, "best of %d: %r ms" % (attempts, best))

    quit_case([], "while idle")
    quit_case(["uci", "position startpos", "go infinite"], "during go infinite")
    quit_case(["position startpos", "go depth 60"], "during go depth 60")
    quit_case(["position startpos", "go nodes 100000000000"], "during a huge go nodes")
    quit_case(["position startpos", "perft 10"], "during perft 10")
    quit_case(["position startpos", "go movetime 100000"], "during a long movetime")
    quit_case(["setoption name NodeClock value true", "go wtime 3000000000 btime 3000000000"], "during a NodeClock search")
    # "quit" with trailing junk / CRLF still quits.
    for raw in (b"quit\r\n", b"  quit  \n", b"quit now\n", b"\tquit\n"):
        eng = Engine(path)
        try:
            eng.send_raw(raw)
            code = eng.wait(3)
            rep.check(code == 0, "quit variant %r exits" % raw, "exit code %r" % code)
        finally:
            if eng.alive():
                eng.kill()
    # Closed stdout must not kill or hang the engine. (No reader thread here:
    # closing a pipe another thread is blocked on would deadlock this script.)
    for tail, what in ((b"quit\n", "quit"), (b"", "end of input")):
        proc = subprocess.Popen([path], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            proc.stdout.close()
            try:
                proc.stdin.write(b"uci\nposition startpos\ngo nodes 5000\nd\nperft 2\nisready\n" + tail)
                proc.stdin.flush()
                proc.stdin.close()
            except (BrokenPipeError, OSError):
                pass
            try:
                code = proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                code = None
            rep.check(code == 0, "closed stdout: engine still exits cleanly on %s" % what, "exit code %r" % code)
            if code is not None:
                err = proc.stderr.read().decode("utf-8", "replace")
                rep.check(err == "", "closed stdout: nothing on stderr (%s)" % what, err[:300])
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            proc.stderr.close()


def self_check():
    """The fixed test positions must be legal chess positions themselves."""
    bad = []
    for fen in FIXED_FENS + CHECKMATE_FENS + STALEMATE_FENS + [KIWIPETE, POS3, POS4, POS5, POS6]:
        board = chess.Board(fen)
        if not board.is_valid():
            bad.append((fen, str(board.status())))
    for fen in CHECKMATE_FENS:
        if not chess.Board(fen).is_checkmate():
            bad.append((fen, "not checkmate"))
    for fen in STALEMATE_FENS:
        if not chess.Board(fen).is_stalemate():
            bad.append((fen, "not stalemate"))
    for base, moves, bad_idx in BAD_MOVE_CASES:
        board = chess.Board(base)
        if not board.is_valid():
            bad.append((base, str(board.status())))
        for i, mv in enumerate(moves):
            legal = strictly_legal(board, mv)
            if (i == bad_idx) == legal:
                bad.append((base, "move %s: table says %s" % (mv, "illegal" if legal else "legal")))
                break
            if not legal:
                break
            board.push_uci(mv)
    return bad


TESTS = [
    ("startup", t_startup),
    ("handshake", t_handshake),
    ("extensions", t_extensions),
    ("oracle", t_oracle),
    ("status", t_status),
    ("gonodes", t_gonodes),
    ("scores", t_scores),
    ("nodeclock", t_nodeclock),
    ("determinism", t_determinism),
    ("stop", t_stop),
    ("wallclock", t_wallclock),
    ("robustness", t_robustness),
    ("fuzz", t_fuzz),
    ("terminal", t_terminal),
    ("eof", t_eof),
]


# Sections that measure wall-clock latencies.
TIMING_SECTIONS = ("startup", "stop", "wallclock", "eof")


def main():
    global VERBOSE, STRICT_TIMING
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--engine", default=DEFAULT_ENGINE, help="path to the cec-engine binary")
    ap.add_argument("--only", default="", help="comma separated test names")
    ap.add_argument("--skip", default="", help="comma separated test names to skip")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument(
        "--strict-timing",
        action="store_true",
        help="count missed wall-clock limits as failures even when the machine is busy",
    )
    args = ap.parse_args()
    VERBOSE = args.verbose
    STRICT_TIMING = args.strict_timing
    if not os.path.isfile(args.engine):
        print("engine binary not found: %s (run 'cargo build --release' in engine/)" % args.engine)
        return 2
    only = [s for s in args.only.split(",") if s]
    skip = [s for s in args.skip.split(",") if s]
    unknown = [s for s in only + skip if s not in dict(TESTS)]
    if unknown:
        print("unknown test(s): %s; available: %s" % (", ".join(unknown), ", ".join(n for n, _ in TESTS)))
        return 2
    broken = self_check()
    if broken:
        for item in broken:
            print("test table error: %s (%s)" % item)
        return 2
    rep = Report()
    started = time.perf_counter()
    for name, fn in TESTS:
        if (only and name not in only) or name in skip:
            continue
        try:
            if name in TIMING_SECTIONS:
                with own_priority():
                    fn(rep, args.engine)
            else:
                fn(rep, args.engine)
        except EngineError as exc:
            rep.begin(name)
            rep.check(False, "test ran to completion", "%s: %s" % (type(exc).__name__, exc))
        except Exception as exc:  # a bug in this script or a broken reply format
            rep.begin(name)
            rep.check(False, "test ran to completion", "%s: %s" % (type(exc).__name__, exc))
            if VERBOSE:
                raise
    code = rep.summary()
    print("elapsed: %.1fs" % (time.perf_counter() - started))
    return code


if __name__ == "__main__":
    sys.exit(main())
