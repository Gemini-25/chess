#!/usr/bin/env python3
"""Independent checks of the match runner (league/cec) for milestone 2.

This is verification tooling, not part of the product. It drives the real
runner (`cec.game.play_game`, `cec.batch.run_batch`, the `python -m cec`
command line) against

  * the real engine (alpha-beta family) at small budgets, and
  * fake engines implemented in this file (`--fake ROLE --script FILE`):
      scripted   a pure-Python UCI player that plays scripted moves with
                 scripted scores and node counts and can inject faults
      referee    a proxy in front of the real engine that answers the rule
                 commands truthfully but returns scripted search scores
      tee        a transparent proxy that logs both directions

and compares what happens with what the specification (docs/spec-v2.md) and
the engine interface contract ask for. Expected values are computed here,
independently of the runner's own helpers wherever that is possible.

    .venv/bin/python tools/m2_runner_checks.py                 # everything
    .venv/bin/python tools/m2_runner_checks.py --only adjudication,faults
    .venv/bin/python tools/m2_runner_checks.py --list

Sections: budget, adjudication, faults, events, wire, modes, determinism,
stockfish, elo, openings, tools (about three minutes in all on two cores;
`determinism` briefly runs three workers). Every line printed is one check:
"PASS name" or "FAIL name: detail". The exit status is the number of failed
checks (capped at 100). python-chess is used for building test games only.
"""

import argparse
import json
import math
import os
import re
import random
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from fractions import Fraction

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LEAGUE = os.path.join(ROOT, "league")
PYTHON = sys.executable
SELF = os.path.abspath(__file__)
STARTPOS = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"

# =============================================================================
# Fake engines
# =============================================================================


def _lookup(table, ply, fallback=None):
    """Value of a {"default": x, "by_ply": {"7": y}} table for a ply."""
    if table is None:
        return fallback
    if not isinstance(table, dict):
        return table
    by_ply = table.get("by_ply") or {}
    if str(ply) in by_ply:
        return by_ply[str(ply)]
    return table.get("default", fallback)


class _Log:
    def __init__(self, path):
        self.path = path

    def write(self, text):
        if not self.path:
            return
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write(text + "\n")


def _say(line):
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def _position_info(line):
    """(side to move 'w'/'b', number of moves) of a `position` command."""
    words = line.split()
    moves = []
    if "moves" in words:
        moves = words[words.index("moves") + 1 :]
    side = "w"
    if len(words) > 1 and words[1] == "fen" and len(words) > 3:
        side = words[3]
    if len(moves) % 2:
        side = "b" if side == "w" else "w"
    return side, len(moves)


def _go_values(line):
    words = line.split()
    out = {}
    for key in ("wtime", "btime", "winc", "binc", "nodes"):
        if key in words:
            try:
                out[key] = int(words[words.index(key) + 1])
            except (ValueError, IndexError):
                pass
    return out


def fake_scripted(script):
    """A pure-Python UCI player driven by a script (see module docstring)."""
    log = _Log(script.get("log"))
    marker = script.get("marker")
    moves = script.get("moves") or []
    faults = script.get("faults") or {}
    side, n_moves = "w", 0
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        log.write("> " + line)
        word = line.split()[0]
        if word == "uci":
            if script.get("startup") == "crash" and not (marker and os.path.exists(marker)):
                if marker:
                    open(marker, "w").close()
                os._exit(3)
            _say("id name fake-scripted")
            for name in ("Hash type spin default 16 min 1 max 1024", "NodeClock type check default false",
                         "DrawScore type spin default 0 min -10000 max 10000", "Seed type string default 0",
                         "Profile type string default <empty>",
                         "BaseBudget type spin default 20000 min 100 max 100000000"):
                _say("option name " + name)
            _say("uciok")
        elif word == "isready":
            _say("readyok")
        elif word == "position":
            side, n_moves = _position_info(line)
        elif word == "go":
            ply = n_moves + 1
            values = _go_values(line)
            remaining = values.get("wtime" if side == "w" else "btime", 0)
            fault = faults.get(str(ply))
            if fault and marker:
                if os.path.exists(marker):
                    fault = None
                else:
                    open(marker, "w").close()
            if fault == "crash":
                os._exit(7)
            if fault == "hang":
                while True:
                    time.sleep(1)
            if fault == "hang_hard":
                signal.signal(signal.SIGTERM, signal.SIG_IGN)
                while True:
                    time.sleep(1)
            move = moves[ply - 1] if ply - 1 < len(moves) else "0000"
            cp_white = _lookup(script.get("cp_white"), ply, 0)
            cp = cp_white if side == "w" else -cp_white
            nodes = _lookup(script.get("nodes"), ply, 100)
            if nodes == "all":
                nodes = remaining
            elif nodes == "over":
                nodes = remaining + 1
            if fault == "illegal":
                move = "a1a1"
            if fault == "over":
                nodes = remaining + 1
            if fault == "exact":
                nodes = remaining
            if fault == "garbage":
                _say("bestmove")
                continue
            if fault == "nonodes":
                _say(f"bestmove {move}")
                continue
            if fault == "negative":
                nodes = -5
            if fault == "internal_error":
                _say("info string internal error: family returned no legal move; using fallback")
            if fault == "eof":
                # Close the pipe itself (sys.stdout.close() keeps fd 1 open)
                # and stay alive: the runner must notice and clean up.
                os.close(1)
                time.sleep(30)
                os._exit(0)
            _say(f"info depth 1 score cp {cp} nodes {nodes} pv {move}")
            log.write(f"< ply {ply} side {side} move {move} cp {cp} nodes {nodes} remaining {remaining}")
            _say(f"bestmove {move}")
        elif word == "quit":
            break
    return 0


def _relay_until(real, prefixes, forward=True):
    """Reads lines of the real engine until one starts with a prefix."""
    while True:
        raw = real.stdout.readline()
        if not raw:
            os._exit(9)
        line = raw.decode("utf-8", "replace").rstrip("\r\n")
        if forward:
            _say(line)
        if any(line == p or line.startswith(p + " ") for p in prefixes):
            return line


def fake_referee(script):
    """Rule commands answered by the real engine, searches by the script."""
    log = _Log(script.get("log"))
    real = subprocess.Popen([script["engine"]], stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)

    def send(line):
        real.stdin.write((line + "\n").encode("utf-8"))
        real.stdin.flush()

    side, n_moves = "w", 0
    go_count = 0
    faults = script.get("faults") or {}
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        log.write("> " + line)
        word = line.split()[0]
        if word == "uci":
            send(line)
            _relay_until(real, ["uciok"])
        elif word == "isready":
            send(line)
            _relay_until(real, ["readyok"])
        elif word in ("legal", "status", "fen", "san"):
            send(line)
            _relay_until(real, [word])
        elif word == "position":
            side, n_moves = _position_info(line)
            send(line)
        elif word == "go":
            go_count += 1
            if faults.get(str(go_count)) == "crash":
                os._exit(5)
            nodes = _go_values(line).get("nodes", 0)
            cp_white = _lookup(script.get("cp_white"), n_moves, 0)
            if nodes == script.get("recheck_nodes"):
                cp_white = _lookup(script.get("recheck"), n_moves, cp_white)
            cp = cp_white if side == "w" else -cp_white
            log.write(f"< search ply {n_moves} nodes {nodes} cp_white {cp_white}")
            _say(f"info depth 1 score cp {cp} nodes {nodes} pv 0000")
            _say("bestmove 0000")
        elif word == "quit":
            send(line)
            break
        else:
            send(line)
    try:
        real.stdin.close()
        real.wait(timeout=5)
    except Exception:  # noqa: BLE001
        real.kill()
    return 0


def fake_tee(script):
    """Transparent proxy that logs both directions (one thread per way)."""
    import threading

    log_path = script["log"]
    lock = threading.Lock()

    def log(text):
        with lock:
            with open(log_path, "a", encoding="utf-8") as handle:
                handle.write(text + "\n")

    real = subprocess.Popen(script["command"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)

    def pump():
        for raw in real.stdout:
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            log("< " + line)
            try:
                sys.stdout.write(line + "\n")
                sys.stdout.flush()
            except (OSError, ValueError):
                break

    thread = threading.Thread(target=pump, daemon=True)
    thread.start()
    for raw in sys.stdin:
        line = raw.rstrip("\r\n")
        log("> " + line)
        try:
            real.stdin.write((line + "\n").encode("utf-8"))
            real.stdin.flush()
        except (OSError, ValueError):
            break
        if line.strip() == "quit":
            break
    try:
        real.stdin.close()
    except (OSError, ValueError):
        pass
    try:
        real.wait(timeout=5)
    except subprocess.TimeoutExpired:
        real.kill()
    thread.join(timeout=2)
    return 0


def fake_main(role, script_path):
    with open(script_path, "r", encoding="utf-8") as handle:
        script = json.load(handle)
    return {"scripted": fake_scripted, "referee": fake_referee, "tee": fake_tee}[role](script)


# =============================================================================
# Check harness
# =============================================================================

sys.path.insert(0, LEAGUE)


class Checks:
    def __init__(self, verbose=False):
        self.passed = 0
        self.failed = []
        self.verbose = verbose
        self.notes = []

    def check(self, name, condition, detail=""):
        if condition:
            self.passed += 1
            print(f"PASS {name}", flush=True)
        else:
            self.failed.append((name, detail))
            print(f"FAIL {name}: {detail}", flush=True)
        return bool(condition)

    def equal(self, name, actual, expected):
        return self.check(name, actual == expected, f"expected {expected!r}, actual {actual!r}")

    def note(self, text):
        self.notes.append(text)
        print(f"NOTE {text}", flush=True)


class Env:
    """Scratch directory, configuration and helpers shared by the sections."""

    def __init__(self, tmp, base_budget):
        from cec.config import Config

        self.tmp = tmp
        self.b = base_budget
        self.Config = Config
        self.real_engine = Config.load().engine_path
        self.counter = 0

    def path(self, name):
        return os.path.join(self.tmp, name)

    def fresh(self, stem, ext=".json"):
        self.counter += 1
        return self.path(f"{stem}-{self.counter:04d}{ext}")

    def config(self, base_budget=None, **overrides):
        # The checks compute budgets by hand with talent multipliers 4x and
        # 16x, so they pin those values instead of reading the shipped
        # defaults (which calibration changes).
        # Every family row of the shipped table is pinned too (milestone 3
        # adds rows for the new families).
        pinned = {"stage1": 1.0, "stage2": 4.0, "stage3": 16.0}
        shipped = self.Config.load().data.get("talent", {}).get("budget_mult", {})
        rows = {name: dict(pinned) for name in set(shipped) | {"default", "alphabeta"}}
        merged = {
            "budget": {"base_budget": int(base_budget or self.b)},
            "talent": {"budget_mult": rows},
        }
        for section, values in overrides.items():
            merged.setdefault(section, {}).update(values)
        return self.Config.load(overrides=merged)

    def script(self, role, script):
        """Writes a script file and returns the command of the fake."""
        path = self.fresh(role)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(script, handle)
        return [PYTHON, SELF, "--fake", role, "--script", path]

    def wrapper(self, command):
        """An executable file that runs `command` (for CEC_ENGINE)."""
        path = self.fresh("engine", ".sh")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("#!/bin/sh\nexec " + " ".join(f"'{part}'" for part in command) + "\n")
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        return path


def read_log(path):
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as handle:
        return [line.rstrip("\n") for line in handle]


def std_profile(name="p", level=10, family="alphabeta", **kw):
    from cec import profiles

    return profiles.make_profile(name, family, level, **kw)


# -- a long quiet game (no capture, no check, no repeated position) -----------


def long_quiet_game(plies=520, seed=7):
    """UCI moves of a legal game from the start position in which no
    position ever repeats, nothing is captured, nobody is checked and the
    halfmove clock stays far below 100: the rules never end it."""
    import chess

    rng = random.Random(seed)
    board = chess.Board()

    def key(b):
        return (b.board_fen(), b.turn, b.castling_rights)

    seen = {key(board)}
    out = []
    while len(out) < plies:
        quiet, pawn = [], []
        for move in sorted(board.legal_moves, key=lambda m: m.uci()):
            if board.is_capture(move) or board.gives_check(move) or move.promotion:
                continue
            is_pawn = board.piece_type_at(move.from_square) == chess.PAWN
            board.push(move)
            k = key(board)
            # Never leave a piece where the opponent could only capture.
            fine = k not in seen and any(not board.is_capture(m) for m in board.legal_moves)
            board.pop()
            if fine:
                (pawn if is_pawn else quiet).append((move, k))
        if board.halfmove_clock >= 60 and pawn:
            move, k = pawn[rng.randrange(len(pawn))]
        elif quiet:
            move, k = quiet[rng.randrange(len(quiet))]
        elif pawn:
            move, k = pawn[rng.randrange(len(pawn))]
        else:
            raise RuntimeError("the quiet game generator got stuck")
        board.push(move)
        seen.add(k)
        out.append(move.uci())
        assert board.halfmove_clock < 100 and not board.is_repetition(2)
    return out


# =============================================================================
# Section: budget (contract items 3 and 7)
# =============================================================================


def exact_calc_mult(level):
    """calc multiplier as a float by geometric interpolation (contract 3)."""
    if level <= 10:
        return 0.7 ** ((10 - level) / 9.0)
    return 1.4 ** ((level - 10) / 10.0)


def section_budget(c, env):
    from cec import budget as budget_mod
    from cec import profiles
    from cec.seeds import DetRng

    config = env.config(
        20000,
        budget={"exchange_rate": {"alphabeta": 1.0, "mcts": 2.5, "human": 0.25, "knowledge": 4.0}},
    )
    c.equal("budget/calc permille at 1, 10, 20", [config.calc_permille(x) for x in (1, 10, 20)], [700, 1000, 1400])
    worst = max(abs(config.calc_permille(x) / 1000.0 - exact_calc_mult(x)) for x in range(1, 21))
    c.check("budget/calc scale is the geometric interpolation (within 0.0005)", worst <= 0.0005, f"worst error {worst}")
    c.check(
        "budget/calc scale is strictly increasing",
        all(config.calc_permille(x) < config.calc_permille(x + 1) for x in range(1, 20)),
        str([config.calc_permille(x) for x in range(1, 21)]),
    )

    rng = DetRng(12345)
    families = ["alphabeta", "mcts", "human", "knowledge"]
    exchange = {"alphabeta": Fraction(1), "mcts": Fraction(5, 2), "human": Fraction(1, 4), "knowledge": Fraction(4)}
    tournaments = {"league": Fraction(1), "cup_final": Fraction(2), "allstar": Fraction(1, 2), "playoff": Fraction(1, 2)}
    talent_mult = {0: Fraction(1), 1: Fraction(1), 2: Fraction(4), 3: Fraction(16)}
    bad = []
    bad_ref = []
    n = 0
    for index in range(4000):
        family = rng.choice(families)
        profile = profiles.random_profile(rng, f"r{index}", family, talent_permille=500)
        b = rng.choice([100, 777, 5000, 20000, 33333])
        tname = rng.choice(sorted(tournaments))
        got = budget_mod.player_budget(profile, config, base_budget=b, tournament=tname)
        talent = profile.get("talent") or {}
        stage = talent.get("stage", 0)
        calc = 20 if stage >= 1 else profile["abilities"]["calc"]
        cm = Fraction(config.calc_permille(calc), 1000)
        cm_float = exact_calc_mult(calc)
        tm = talent_mult[stage]
        binge = stage >= 1 and talent.get("flaw") == "budget_binge"
        base = 30 * b * exchange[family] * cm * tm * tournaments[tname]
        inc = Fraction(b, 2) * exchange[family] * cm * (1 if binge else tm) * tournaments[tname]
        n += 1
        if got["base"] != max(1, math.floor(base)) or got["inc"] != math.floor(inc):
            bad.append((index, family, stage, talent.get("flaw"), calc, b, tname, got["base"], str(base), got["inc"], str(inc)))
        # Against the un-rounded geometric multiplier: within 0.06%.
        approx = 30 * b * float(exchange[family]) * cm_float * float(tm) * float(tournaments[tname])
        if abs(got["base"] - approx) > 0.0006 * approx + 1:
            bad.append((index, "float", got["base"], approx))
        # Referee budget (contract item 7): exchange rate excluded.
        other = profiles.random_profile(rng, f"o{index}", rng.choice(families), talent_permille=500)
        got_other = budget_mod.player_budget(other, config, base_budget=b, tournament=tname)

        def average(p):
            t = p.get("talent") or {}
            st = t.get("stage", 0)
            cl = 20 if st >= 1 else p["abilities"]["calc"]
            cmx = Fraction(config.calc_permille(cl), 1000)
            bg = st >= 1 and t.get("flaw") == "budget_binge"
            base_noex = math.floor(30 * b * cmx * talent_mult[st] * tournaments[tname])
            inc_noex = math.floor(Fraction(b, 2) * cmx * (1 if bg else talent_mult[st]) * tournaments[tname])
            # A game of 60 own moves spends base + 60 increments.
            return (base_noex + 60 * inc_noex) // 60

        expected_ref = max(8 * b, 4 * max(average(profile), average(other)))
        got_ref = budget_mod.referee_budget(config, b, [got["average"], got_other["average"]])
        if got_ref != expected_ref:
            bad_ref.append((index, got_ref, expected_ref))
    c.check(f"budget/base and increment of {n} random profiles match contract item 3", not bad, str(bad[:3]))
    c.check(f"budget/referee budget of {n} random pairings matches contract item 7", not bad_ref, str(bad_ref[:3]))

    # Spot values that can be checked by hand (B = 20000, alphabeta 1.0).
    cfg = env.config(20000)
    std = budget_mod.player_budget(std_profile(), cfg)
    c.equal("budget/standard player: base 600000, inc 10000, average 20000", (std["base"], std["inc"], std["average"]), (600000, 10000, 20000))
    perfect = budget_mod.player_budget(std_profile(level=20), cfg)
    c.equal("budget/all-20 player: base 840000, inc 14000", (perfect["base"], perfect["inc"]), (840000, 14000))
    low = budget_mod.player_budget(std_profile(level=1), cfg)
    c.equal("budget/all-1 player: base 420000, inc 7000", (low["base"], low["inc"]), (420000, 7000))
    s2 = budget_mod.player_budget(std_profile(talent=profiles.talent_block(2, flaw="none")), cfg)
    c.equal("budget/stage 2 counts as calc 20 and gets 4x: base 3360000, inc 56000", (s2["base"], s2["inc"]), (3360000, 56000))
    binge = budget_mod.player_budget(std_profile(talent=profiles.talent_block(3, flaw="budget_binge")), cfg)
    c.equal(
        "budget/stage 3 budget_binge: base 16x, increment NOT multiplied",
        (binge["base"], binge["inc"]),
        (30 * 20000 * 14 // 10 * 16, 14000),
    )
    s0binge = budget_mod.player_budget(std_profile(talent={"stage": 0, "flaw": "budget_binge"}), cfg)
    c.equal("budget/flaw without awakening changes nothing", (s0binge["base"], s0binge["inc"]), (600000, 10000))
    final = budget_mod.player_budget(std_profile(), cfg, tournament="cup_final")
    c.equal("budget/cup final doubles the budget", (final["base"], final["inc"]), (1200000, 20000))
    c.equal("budget/referee for two standard players is 8B", budget_mod.referee_budget(cfg, 20000, [std["average"]] * 2), 160000)
    c.equal(
        "budget/referee for a stage-2 player is 4 x 5.6B",
        budget_mod.referee_budget(cfg, 20000, [std["average"], s2["average"]]),
        4 * 112000,
    )
    c.equal("budget/re-check budget is 8 x the referee budget", budget_mod.recheck_budget(cfg, 160000), 1280000)
    # Allowance formula of contract item 4.
    rows = [(-200, 15), (0, 30), (200, 45)]
    c.check(
        "budget/per-move allowance k = 15, 30, 45 at habit -2, 0, +2",
        all(budget_mod.move_allowance(900000, 7, h) == 900000 // k + 7 for h, k in rows),
        str([budget_mod.move_allowance(900000, 7, h) for h, _ in rows]),
    )
    c.equal("budget/allowance never exceeds what is left", budget_mod.move_allowance(10, 50, 0), 10)


# =============================================================================
# Scripted games through the real game loop
# =============================================================================


def scripted_game(env, moves, referee_cp, own_white=None, own_black=None, recheck=None, mode="every_move",
                  nodes_white=None, nodes_black=None, faults_white=None, faults_black=None, referee_faults=None,
                  adjudication=None, marker_white=None, marker_black=None, fen=STARTPOS, timeout=None,
                  base_budget=None, startup_white=None, profile_white=None, profile_black=None, armageddon=False,
                  detect_events=True):
    """Plays one game in which both players follow `moves` and report the
    scripted own scores (White's view), and the referee reports the scripted
    scores. Returns (result or exception, logs)."""
    from cec import budget as budget_mod
    from cec import game

    b = base_budget or env.b
    config = env.config(b)
    pw = profile_white or std_profile("white")
    pb = profile_black or std_profile("black")
    averages = [budget_mod.player_budget(p, config)["average"] for p in (pw, pb)]
    referee_nodes = budget_mod.referee_budget(config, b, averages)
    logs = {"w": env.fresh("log-w", ".txt"), "b": env.fresh("log-b", ".txt"), "r": env.fresh("log-r", ".txt")}
    referee_cmd = env.script(
        "referee",
        {
            "engine": env.real_engine,
            "cp_white": referee_cp,
            "recheck": recheck,
            "recheck_nodes": 8 * referee_nodes,
            "log": logs["r"],
            "faults": referee_faults or {},
        },
    )
    white_cmd = env.script(
        "scripted",
        {"moves": moves, "cp_white": own_white, "nodes": nodes_white, "faults": faults_white or {},
         "marker": marker_white, "log": logs["w"], "startup": startup_white},
    )
    black_cmd = env.script(
        "scripted",
        {"moves": moves, "cp_white": own_black, "nodes": nodes_black, "faults": faults_black or {},
         "marker": marker_black, "log": logs["b"]},
    )
    white = {"profile": pw, "command": white_cmd}
    black = {"profile": pb, "command": black_cmd}
    if timeout:
        white["move_timeout_s"] = timeout
        black["move_timeout_s"] = timeout
    job = {
        "job_id": "scripted",
        "white": white,
        "black": black,
        "opening": {"fen": fen},
        "seed": 99,
        "referee_mode": mode,
        "armageddon": armageddon,
        "detect_events": detect_events,
    }
    if adjudication:
        job["adjudication"] = adjudication
    previous = os.environ.get("CEC_ENGINE")
    os.environ["CEC_ENGINE"] = env.wrapper(referee_cmd)
    try:
        result = game.play_game(job, config)
    except Exception as exc:  # noqa: BLE001 - the caller inspects it
        result = exc
    finally:
        if previous is None:
            os.environ.pop("CEC_ENGINE", None)
        else:
            os.environ["CEC_ENGINE"] = previous
    info = {"logs": logs, "referee_nodes": referee_nodes, "config": config}
    return result, info


def outcome(result):
    if isinstance(result, Exception):
        return ("EXC", type(result).__name__, str(result)[:120])
    return (result["result"], result["termination"], result["plies"])


def table(default, **by_ply):
    return {"default": default, "by_ply": {k.lstrip("p"): v for k, v in by_ply.items()}}


def plies_table(default, mapping):
    return {"default": default, "by_ply": {str(k): v for k, v in mapping.items()}}


# =============================================================================
# Section: adjudication (spec "경기 운영": resign, draw, re-check, move cap)
# =============================================================================


def section_adjudication(c, env):
    quiet = long_quiet_game(520)
    c.check("adjudication/test game: 520 quiet plies generated", len(quiet) == 520)

    def both(name, expected, **kw):
        """Runs a scenario with the every-move and the on-demand referee."""
        outs = {}
        for mode in ("every_move", "on_demand"):
            result, info = scripted_game(env, quiet, mode=mode, **kw)
            outs[mode] = (result, info)
            c.equal(f"adjudication/{name} [{mode}]", outcome(result), expected)
        a, b = outs["every_move"][0], outs["on_demand"][0]
        if not isinstance(a, Exception) and not isinstance(b, Exception):
            c.check(
                f"adjudication/{name}: on_demand needs no more referee searches than every_move",
                b["referee_calls"] <= a["referee_calls"],
                f"{b['referee_calls']} > {a['referee_calls']}",
            )
        return outs

    # -- resignation -----------------------------------------------------------
    # White moves first; Black's own score exists from ply 2 on, so the ten
    # consecutive plies are 2..11.
    outs = both("resign: referee +6.00, loser's own -3.50 for 10 plies -> 1-0 at ply 11",
                ("1-0", "adjudication_resign", 11), referee_cp=600, own_white=100, own_black=350)
    result, info = outs["every_move"]
    if not isinstance(result, Exception):
        log = result["adjudication_log"]
        c.check("adjudication/resign is logged with its re-check", len(log) == 1 and log[0]["confirmed"] and log[0]["ply"] == 11, str(log))
        searches = [l for l in read_log(info["logs"]["r"]) if l.startswith("< search")]
        rechecks = [l for l in searches if f"nodes {8 * info['referee_nodes']} " in l]
        c.check("adjudication/the re-check uses exactly 8 x the referee budget, once, at ply 11",
                len(rechecks) == 1 and "ply 11 " in rechecks[0], str(rechecks))
        normal = [l for l in searches if f"nodes {info['referee_nodes']} " in l]
        c.equal("adjudication/every-move referee searched the start and every ply once", len(normal), 12)
    both("resign thresholds are inclusive (+5.00 / -3.00)", ("1-0", "adjudication_resign", 11),
         referee_cp=500, own_white=0, own_black=300)
    both("no resignation at referee +4.99", ("1/2-1/2", "move_cap", 500), referee_cp=499, own_white=499, own_black=499)
    both("no resignation when the loser sees only -2.99", ("1/2-1/2", "move_cap", 500),
         referee_cp=900, own_white=900, own_black=299)
    both("winner's own score is irrelevant", ("1-0", "adjudication_resign", 11), referee_cp=600, own_white=-900, own_black=300)
    both("black wins: referee -6.00, White's own -3.00 -> 0-1 at ply 10", ("0-1", "adjudication_resign", 10),
         referee_cp=-600, own_white=-300, own_black=0)
    both("streak broken by one referee score of +4.99 at ply 7 -> ply 17", ("1-0", "adjudication_resign", 17),
         referee_cp=plies_table(600, {7: 499}), own_white=0, own_black=300)
    # Black reports -1.00 at ply 8 (its own move); the stale value also covers ply 9.
    both("streak broken by the loser's own score at ply 8 -> ply 19", ("1-0", "adjudication_resign", 19),
         referee_cp=600, own_white=0, own_black=plies_table(300, {8: 100}))
    outs = both("re-check fails at ply 11 (+4.00), streak starts again -> ply 21", ("1-0", "adjudication_resign", 21),
                referee_cp=600, own_white=0, own_black=300, recheck=plies_table(600, {11: 400}))
    result, _ = outs["on_demand"]
    if not isinstance(result, Exception):
        log = [(e["ply"], e["confirmed"]) for e in result["adjudication_log"]]
        c.equal("adjudication/failed and confirmed re-check are both logged", log, [(11, False), (21, True)])

    # -- draw ------------------------------------------------------------------
    # The rule since 2026-11-30 (config/league.toml [adjudication]): after
    # ply 80, referee within +-0.10 and both players within +-1.00 for 16
    # plies, so the earliest draw is ply 96.
    both("draw: everything 0.00 -> draw at ply 96 (plies 81..96)", ("1/2-1/2", "adjudication_draw", 96),
         referee_cp=0, own_white=0, own_black=0)
    both("draw thresholds are inclusive (referee 0.10, players +-1.00)", ("1/2-1/2", "adjudication_draw", 96),
         referee_cp=-10, own_white=100, own_black=-100)
    both("no draw at referee 0.11", ("1/2-1/2", "move_cap", 500), referee_cp=11, own_white=0, own_black=0)
    both("no draw when one player sees 1.01", ("1/2-1/2", "move_cap", 500), referee_cp=0, own_white=0, own_black=101)
    both("draw streak broken at ply 95 -> draw at ply 111", ("1/2-1/2", "adjudication_draw", 111),
         referee_cp=plies_table(0, {95: 30}), own_white=0, own_black=0)
    both("draw re-check fails at ply 96 -> draw at ply 112", ("1/2-1/2", "adjudication_draw", 112),
         referee_cp=0, own_white=0, own_black=0, recheck=plies_table(0, {96: 40}))
    both("plies before 81 do not count even when everything was level from the start",
         ("1/2-1/2", "adjudication_draw", 96), referee_cp=plies_table(0, {80: 0}), own_white=0, own_black=0)
    # Resignation wins over a draw streak that completes on the same ply: not constructible (|ref| differs).

    # -- move cap --------------------------------------------------------------
    outs = both("move cap: 500 plies, then a draw", ("1/2-1/2", "move_cap", 500), referee_cp=200, own_white=200, own_black=200)
    result, _ = outs["every_move"]
    if not isinstance(result, Exception):
        c.equal("adjudication/move cap: exactly 500 move records", len(result["moves"]), 500)
        c.equal("adjudication/move cap: last record is ply 500", result["moves"][-1]["ply"], 500)

    # -- plies of the opening ----------------------------------------------------
    # The spec counts moves of the game ("80수 이후", "한 판은 최대 500수");
    # an opening of 8 plies is part of the game.
    try:
        import chess

        board = chess.Board()
        for uci in quiet[:8]:
            board.push_uci(uci)
        fen8 = board.fen()
        result, _ = scripted_game(env, quiet[8:], referee_cp=0, own_white=0, own_black=0, fen=fen8)
        c.equal("adjudication/an 8-ply opening counts towards the 80 plies (draw at game ply 96 = 88 plies after the opening)",
                outcome(result), ("1/2-1/2", "adjudication_draw", 88))
        result, _ = scripted_game(env, quiet[8:], referee_cp=200, own_white=200, own_black=200, fen=fen8, mode="on_demand")
        c.equal("adjudication/an 8-ply opening counts towards the 500-ply cap (492 plies after the opening)",
                outcome(result), ("1/2-1/2", "move_cap", 492))
    except ImportError:
        c.note("python-chess not available: opening-ply checks skipped")

    # -- armageddon: a drawn game is a black win ---------------------------------
    result, _ = scripted_game(env, quiet, referee_cp=0, own_white=0, own_black=0, armageddon=True)
    c.equal("adjudication/armageddon: adjudicated draw counts as 0-1", outcome(result), ("0-1", "adjudication_draw", 96))


# =============================================================================
# Section: faults (budget loss, illegal move, crash, hang, protocol)
# =============================================================================


def leftover_processes(needle):
    """PIDs of running processes whose command line contains `needle`."""
    found = []
    for pid in os.listdir("/proc") if os.path.isdir("/proc") else []:
        if not pid.isdigit() or int(pid) == os.getpid():
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as handle:
                cmd = handle.read().replace(b"\0", b" ").decode("utf-8", "replace")
            with open(f"/proc/{pid}/stat", "r") as handle:
                state = handle.read().rsplit(")", 1)[1].split()[0]
        except OSError:
            continue
        if needle in cmd and state != "Z":
            found.append((int(pid), cmd[:100]))
    return found


def section_faults(c, env):
    quiet = long_quiet_game(60)
    cap = {"max_plies": 40}
    kw = dict(referee_cp=0, own_white=0, own_black=0, adjudication=cap, mode="on_demand")

    result, info = scripted_game(env, quiet, **kw)
    c.equal("faults/clean scripted game runs to the cap", outcome(result), ("1/2-1/2", "move_cap", 40))
    if not isinstance(result, Exception):
        # Bookkeeping from the engine's own log: what it was told and what it reported.
        ok = True
        detail = ""
        for side, key in (("w", "white"), ("b", "black")):
            remaining = result["budgets"][key]["base"]
            inc = result["budgets"][key]["inc"]
            lines = read_log(info["logs"][side])
            gos = [l for l in lines if l.startswith("> go")]
            answers = [l for l in lines if l.startswith("< ply")]
            for go, answer in zip(gos, answers):
                told = _go_values(go[2:])
                mine = told["wtime" if side == "w" else "btime"]
                if mine != remaining or told["winc" if side == "w" else "binc"] != inc:
                    ok = False
                    detail = f"{side}: told {told}, expected remaining {remaining} inc {inc}"
                nodes = int(answer.split(" nodes ")[1].split()[0])
                remaining = remaining - nodes + inc
            final = [m["remaining"] for m in result["moves"] if m["side"] == side][-1]
            if final != remaining:
                ok = False
                detail = f"{side}: final remaining {final}, expected {remaining}"
        c.check("faults/remaining = previous - reported nodes + increment, and the engine is told exactly that", ok, detail)

    # -- budget ------------------------------------------------------------------
    result, _ = scripted_game(env, quiet, faults_white={"7": "exact"}, **kw)
    c.equal("faults/spending exactly what is left is allowed", outcome(result), ("1/2-1/2", "move_cap", 40))
    if not isinstance(result, Exception):
        rec = result["moves"][6]
        c.equal("faults/after spending everything the budget is the increment", rec["remaining"], result["budgets"]["white"]["inc"])
    result, _ = scripted_game(env, quiet, faults_white={"7": "over"}, **kw)
    c.equal("faults/one node more than what is left loses on budget (White, ply 7)", outcome(result), ("0-1", "budget", 6))
    if not isinstance(result, Exception):
        c.check("faults/budget loss is recorded as an error and not replayed",
                result["attempts"] == 1 and [e["kind"] for e in result["errors"]] == ["budget"], str(result["errors"]))
    result, _ = scripted_game(env, quiet, faults_black={"8": "over"}, **kw)
    c.equal("faults/budget loss of Black at ply 8", outcome(result), ("1-0", "budget", 7))

    # -- illegal move --------------------------------------------------------------
    result, _ = scripted_game(env, quiet, faults_black={"4": "illegal"}, **kw)
    c.equal("faults/illegal move loses at once (Black, ply 4)", outcome(result), ("1-0", "illegal_move", 3))
    if not isinstance(result, Exception):
        c.check("faults/illegal move is recorded and not replayed",
                result["attempts"] == 1 and [e["kind"] for e in result["errors"]] == ["illegal_move"], str(result["errors"]))

    # -- crash -----------------------------------------------------------------------
    marker = env.fresh("marker", ".flag")
    result, _ = scripted_game(env, quiet, faults_white={"9": "crash"}, marker_white=marker, **kw)
    c.equal("faults/one crash: the game is replayed and completes", outcome(result), ("1/2-1/2", "move_cap", 40))
    if not isinstance(result, Exception):
        c.check("faults/one crash: attempts = 2 and the crash is in the error log",
                result["attempts"] == 2 and [(e["attempt"], e["kind"], e["side"], e["ply"]) for e in result["errors"]] == [(1, "crash", "w", 9)],
                str(result["errors"]))
    result, _ = scripted_game(env, quiet, faults_white={"9": "crash"}, **kw)
    c.equal("faults/crash in both attempts loses", outcome(result), ("0-1", "crash", 8))
    if not isinstance(result, Exception):
        c.equal("faults/two crashes: two errors", [(e["attempt"], e["kind"]) for e in result["errors"]], [(1, "crash"), (2, "crash")])
    result, _ = scripted_game(env, quiet, faults_black={"6": "eof"}, **kw)
    c.equal("faults/closing the output counts as a crash", outcome(result), ("1-0", "crash", 5))

    # -- no response -------------------------------------------------------------------
    started = time.monotonic()
    result, _ = scripted_game(env, quiet, faults_black={"6": "hang"}, timeout=1.0, **kw)
    elapsed = time.monotonic() - started
    c.equal("faults/no answer in both attempts loses (Black, ply 6)", outcome(result), ("1-0", "no_response", 5))
    c.check("faults/the watchdog fires after the configured time (2 attempts x 1 s)", elapsed < 12, f"{elapsed:.1f}s")
    marker = env.fresh("marker", ".flag")
    result, _ = scripted_game(env, quiet, faults_black={"6": "hang_hard"}, marker_black=marker, timeout=1.0, **kw)
    c.equal("faults/one hang (engine ignores SIGTERM): replayed and completed", outcome(result), ("1/2-1/2", "move_cap", 40))
    time.sleep(0.5)
    left = leftover_processes(env.tmp)
    c.check("faults/no fake engine process is left behind after hangs and crashes", not left, str(left))

    # -- unintelligible answers ----------------------------------------------------------
    result, _ = scripted_game(env, quiet, faults_white={"5": "nonodes"}, **kw)
    c.equal("faults/bestmove without a node count: replayed, then lost", outcome(result), ("0-1", "protocol", 4))
    result, _ = scripted_game(env, quiet, faults_white={"5": "garbage"}, **kw)
    c.equal("faults/bestmove without a move: replayed, then lost", outcome(result), ("0-1", "protocol", 4))
    result, _ = scripted_game(env, quiet, faults_white={"5": "negative"}, **kw)
    c.equal("faults/negative node count: replayed, then lost", outcome(result), ("0-1", "protocol", 4))

    # -- an internal error the engine survived -----------------------------------------------
    # docs/engine-interface.md, section 6: "info string internal error ...
    # (engine bug, the runner records it as an engine error)".
    result, _ = scripted_game(env, quiet, faults_white={"5": "internal_error"}, **kw)
    if not isinstance(result, Exception):
        stored = json.dumps(result["errors"]) + json.dumps([m["extras"] for m in result["moves"]])
        c.check(
            "faults/an 'info string internal error' line of an engine is recorded as an engine error",
            "internal" in stored,
            f"errors={result['errors']}, the text appears nowhere in the game record",
        )
    else:
        c.check("faults/internal error scenario ran", False, str(result))

    # -- crash at start-up ----------------------------------------------------------------------
    marker = env.fresh("marker", ".flag")
    result, _ = scripted_game(env, quiet, startup_white="crash", marker_white=marker, **kw)
    c.equal("faults/crash during start-up once: replayed and completed", outcome(result), ("1/2-1/2", "move_cap", 40))

    # -- referee failure ---------------------------------------------------------------------------
    result, _ = scripted_game(env, quiet, referee_cp=0, own_white=0, own_black=0, adjudication=cap,
                              mode="every_move", referee_faults={"3": "crash"})
    c.check("faults/referee crash in both attempts aborts the game without a loser",
            isinstance(result, Exception) and type(result).__name__ == "GameAborted", str(outcome(result)))


# =============================================================================
# Section: events (spec "규칙 기반 자동 해설")
# =============================================================================


def fake_fen(white, black):
    """A pseudo-FEN whose placement field holds the given piece letters."""
    return f"{white}K/{black.lower()}k w - - 0 1"


def section_events(c, env):
    from cec import events as ev

    settings = ev.EventSettings(env.config().events)

    def run(start_cp, start, plies, recheck=None):
        return ev.detect_events(settings, start_cp, start, plies, recheck=recheck)

    def kinds(events, confirmed=None):
        return [(e["kind"], e["side"], e["ply"]) for e in events if confirmed is None or e["confirmed"] == confirmed]

    full_w, full_b = "QRRBBNNPPPPPPPP", "QRRBBNNPPPPPPPP"
    start = fake_fen(full_w, full_b)

    # ---- blunder -------------------------------------------------------------------
    for loss, expect in ((199, []), (200, [("blunder", "w", 1)])):
        got = run(50, start, [("w", 50 - loss, start)], recheck=lambda ply: (50, 50 - loss))
        c.equal(f"events/blunder: a loss of {loss} cp by White", kinds(got, True), expect)
    got = run(-50, start, [("b", -50 + 200, start)], recheck=lambda ply: (-50, 150))
    c.equal("events/blunder by Black (signs)", kinds(got, True), [("blunder", "b", 1)])
    for before, expect in ((499, 1), (500, 0), (-499, 1), (-500, 0)):
        got = run(before, start, [("w", before - 300, start)], recheck=lambda ply, b=before: (b, b - 300))
        c.equal(f"events/blunder from {before:+d} cp: {'counted' if expect else 'not counted (already decided)'}",
                len(kinds(got, True)), expect)
    got = run(50, start, [("w", -200, start)], recheck=lambda ply: (50, -100))
    c.check("events/blunder rejected by the re-check is kept as unconfirmed",
            kinds(got, True) == [] and kinds(got, False) == [("blunder", "w", 1)], str(got))

    # ---- sacrifice --------------------------------------------------------------------
    rc = lambda ply: (30, 30)  # noqa: E731 - re-check agrees with the referee
    # White gives a bishop for a pawn (BxP, KxB), the score holds.
    f1 = fake_fen(full_w, full_b.replace("P", "", 1))
    f2 = fake_fen(full_w.replace("B", "", 1), full_b.replace("P", "", 1))
    got = run(30, start, [("w", 30, f1), ("b", 30, f2), ("w", 30, f2), ("b", 30, f2)], recheck=rc)
    c.equal("events/sacrifice: bishop for pawn (2 pawns down), score kept", kinds(got, True), [("sacrifice", "w", 1)])
    got = run(30, start, [("w", 30, f1), ("b", 30, f2), ("w", 30, f2)], recheck=rc)
    c.equal("events/sacrifice: nothing is reported while the exchange may still be running (1 quiet ply)", kinds(got), [])
    got = run(30, start, [("w", 30, f1), ("b", 30, f2), ("w", 9, f2), ("b", 9, f2)], recheck=lambda ply: (30, 9))
    c.equal("events/sacrifice: a drop of 21 cp is not 'maintained'", kinds(got, True), [])
    # Only one pawn down: knight for two pawns.
    g1 = fake_fen(full_w, full_b.replace("P", "", 1))
    g2 = fake_fen(full_w.replace("N", "", 1), full_b.replace("P", "", 1))
    g3 = fake_fen(full_w.replace("N", "", 1), full_b.replace("P", "", 2))
    got = run(30, start, [("w", 30, g1), ("b", 30, g2), ("w", 30, g3), ("b", 30, g3), ("w", 30, g3)], recheck=rc)
    c.equal("events/sacrifice: knight for two pawns (1 pawn down) is not enough", kinds(got), [])
    # Plain queen trade: QxQ, RxQ.
    q1 = fake_fen(full_w, full_b.replace("Q", "", 1))
    q2 = fake_fen(full_w.replace("Q", "", 1), full_b.replace("Q", "", 1))
    got = run(0, start, [("w", 0, q1), ("b", 0, q2), ("w", 0, q2), ("b", 0, q2)], recheck=lambda ply: (0, 0))
    c.equal("events/exchange: queen trade with immediate recapture is no sacrifice", kinds(got), [])
    # A recapture delayed by two quiet plies: Black moves, White takes the
    # queen, two quiet plies, Black takes the queen back.
    seq = [("b", 0, start), ("w", 0, q1), ("b", 0, q1), ("w", 0, q1), ("b", 0, q2), ("w", 0, q2), ("b", 0, q2)]
    got = run(0, start, seq, recheck=lambda ply: (0, 0))
    c.note("events: a recapture delayed by two quiet plies is, by the spec's own definition of a quiet "
           f"point, two separate material changes; detector output {kinds(got)}")
    # With strictly alternating sides the shortest in-between form is: White
    # takes the queen (1), Black takes a knight instead (2), White takes a
    # bishop (3), Black takes the queen (4): level again, no quiet point inside.
    r1 = fake_fen(full_w, full_b.replace("Q", "", 1))                                   # W takes Q
    r2 = fake_fen(full_w.replace("N", "", 1), full_b.replace("Q", "", 1))               # B takes N instead
    r3 = fake_fen(full_w.replace("N", "", 1), full_b.replace("Q", "", 1).replace("B", "", 1))  # W takes B
    r4 = fake_fen(full_w.replace("N", "", 1).replace("Q", "", 1), full_b.replace("Q", "", 1).replace("B", "", 1))  # B takes Q
    got = run(0, start, [("w", 0, r1), ("b", 0, r2), ("w", 0, r3), ("b", 0, r4), ("w", 0, r4), ("b", 0, r4)],
              recheck=lambda ply: (0, 0))
    c.equal("events/exchange: a four-capture sequence that ends level is no sacrifice", kinds(got), [])
    # Desperado: a piece is left hanging, the opponent takes, the score holds.
    h1 = fake_fen(full_w.replace("R", "", 1), full_b)
    got = run(30, start, [("b", 30, start), ("w", 30, start), ("b", 30, h1), ("w", 30, h1), ("b", 30, h1)], recheck=rc)
    c.equal("events/sacrifice: rook left en prise and taken, score kept -> the move before the capture",
            kinds(got, True), [("sacrifice", "w", 2)])
    # Losing a piece (score drops) is not a sacrifice but a blunder.
    got = run(30, start, [("b", 30, start), ("w", -470, start), ("b", -470, h1), ("w", -470, h1), ("b", -470, h1)],
              recheck=lambda ply: (30, -470))
    c.equal("events/losing a rook is a blunder, not a sacrifice", kinds(got, True), [("blunder", "w", 2)])
    # Promotion by the opponent is not material given up.
    p1 = fake_fen(full_w, full_b.replace("P", "", 1) + "Q")
    got = run(-800, start, [("b", -800, p1), ("w", -800, p1), ("b", -800, p1)], recheck=lambda ply: (-800, -800))
    c.equal("events/the opponent's promotion is not a sacrifice", kinds(got), [])

    # A real queen sacrifice that mates at once (Philidor's legacy):
    # 1.Qg8+ Rxg8 2.Nf7#. Material: White is 9 pawns down when the game ends,
    # the referee score never drops (mate in 2 -> mate).
    try:
        import chess

        board = chess.Board("5r1k/6pp/7N/8/2Q5/8/8/6K1 w - - 0 1")
        fens = []
        for uci in ("c4g8", "f8g8", "h6f7"):
            board.push_uci(uci)
            fens.append(board.fen())
        assert board.is_checkmate()
        plies = [("w", 31999, fens[0]), ("b", 31999, fens[1]), ("w", 32000, fens[2])]
        got = run(31998, "5r1k/6pp/7N/8/2Q5/8/8/6K1 w - - 0 1", plies, recheck=lambda ply: (31998, 31999))
        c.equal(
            "events/sacrifice: queen sacrifice followed by mate (1.Qg8+ Rxg8 2.Nf7#) is reported",
            [k for k in kinds(got) if k[0] == "sacrifice"],
            [("sacrifice", "w", 1)],
        )
    except ImportError:
        c.note("python-chess not available: smothered-mate sacrifice check skipped")

    # ---- reversal -------------------------------------------------------------------
    def reversal(seq, start_cp=0):
        plies = [("w" if i % 2 == 0 else "b", cp, start) for i, cp in enumerate(seq)]
        return [k for k in kinds(run(start_cp, start, plies)) if k[0] == "reversal"]

    c.equal("events/reversal: +1.00 then -1.00 held for 6 plies", reversal([100] + [-100] * 6), [("reversal", "b", 2)])
    c.equal("events/reversal: held for 5 plies only", reversal([100] + [-100] * 5), [])
    c.equal("events/reversal: +0.99 is not an advantage", reversal([99] + [-100] * 8), [])
    c.equal("events/reversal: -0.99 does not take it over", reversal([100] + [-99] * 8), [])
    c.equal("events/reversal: interrupted hold starts again", reversal([100] + [-100] * 5 + [0] + [-100] * 5), [])
    if reversal([-150] * 6, start_cp=150) != [("reversal", "b", 1)]:
        c.note("events: a lead of the start position itself is not remembered by the reversal detector "
               "(harmless while openings are within +-0.50)")
    c.equal("events/reversal: there and back are two events",
            reversal([100] + [-100] * 6 + [100] * 6), [("reversal", "b", 2), ("reversal", "w", 8)])

    # ---- accuracy loss -------------------------------------------------------------------
    c.equal("events/accuracy loss of White: 80 -> 30 = 50", ev.accuracy_loss(80, 30, "w"), 50)
    c.equal("events/accuracy loss of Black: -80 -> -30 = 50", ev.accuracy_loss(-80, -30, "b"), 50)
    c.equal("events/accuracy loss below 0 is 0", ev.accuracy_loss(30, 80, "w"), 0)

    # ---- the whole pipeline through the game loop (scripted referee) -----------------------
    quiet = long_quiet_game(60)
    cap = {"max_plies": 30}
    # White blunders at ply 5 (referee +0.20 -> -2.50); the re-check agrees.
    ref = plies_table(20, {p: -250 for p in range(5, 31)})
    result, info = scripted_game(env, quiet, referee_cp=ref, own_white=0, own_black=0, adjudication=cap)
    if isinstance(result, Exception):
        c.check("events/pipeline ran", False, str(result))
        return
    got = [(e["kind"], e["side"], e["ply"], e["confirmed"]) for e in result["events"]]
    c.equal("events/pipeline: blunder at ply 5 confirmed, reversal not (no +1.00 lead before)", got, [("blunder", "w", 5, True)])
    searches = [l for l in read_log(info["logs"]["r"]) if l.startswith("< search") and f"nodes {8 * info['referee_nodes']} " in l]
    c.equal("events/pipeline: the re-check searched the positions before and after the move with 8 x the budget",
            sorted(int(l.split()[3]) for l in searches), [4, 5])
    rec = result["moves"][4]
    c.equal("events/pipeline: per-move loss stored with the move", (rec["ply"], rec["loss_cp"], rec["ref_cp"]), (5, 270, -250))
    # The re-check disagrees: stored but not confirmed.
    result, _ = scripted_game(env, quiet, referee_cp=ref, own_white=0, own_black=0, adjudication=cap,
                              recheck=plies_table(20, {p: -100 for p in range(5, 31)}))
    if not isinstance(result, Exception):
        got = [(e["kind"], e["side"], e["ply"], e["confirmed"]) for e in result["events"]]
        c.equal("events/pipeline: a blunder the re-check does not confirm is stored unconfirmed", got, [("blunder", "w", 5, False)])
    # on_demand: no events at all (documented), but the same game.
    result2, _ = scripted_game(env, quiet, referee_cp=ref, own_white=0, own_black=0, adjudication=cap, mode="on_demand")
    if not isinstance(result2, Exception):
        c.equal("events/on_demand mode detects no events (every-move referee only)", result2["events"], [])


# =============================================================================
# Section: wire (what the runner really sends to the engines, real engine)
# =============================================================================


def split_tee(lines):
    """Splits a tee log into searches: [(position line, go line, [output lines])]."""
    searches = []
    position = None
    current = None
    for line in lines:
        if line.startswith("> position"):
            position = line[2:]
        elif line.startswith("> go"):
            current = (position, line[2:], [])
            searches.append(current)
        elif line.startswith("< ") and current is not None:
            current[2].append(line[2:])
    return searches


def last_info(output):
    """(nodes, score kind, score value, depth, pv, bestmove, strings) of one search."""
    nodes = kind = value = depth = None
    pv = []
    best = None
    strings = {}
    for line in output:
        words = line.split()
        if line.startswith("info string"):
            for token in words[2:]:
                key, sep, val = token.partition("=")
                if sep:
                    strings[key] = val
        elif line.startswith("info") and "nodes" in words:
            nodes = int(words[words.index("nodes") + 1])
            depth = int(words[words.index("depth") + 1]) if "depth" in words else None
            if "score" in words:
                i = words.index("score")
                kind, value = words[i + 1], int(words[i + 2])
            pv = words[words.index("pv") + 1 :] if "pv" in words else []
        elif line.startswith("bestmove"):
            best = words[1]
            break
    return nodes, kind, value, depth, pv, best, strings


def to_cp(kind, value):
    if kind == "mate":
        return (32000 - abs(value)) * (1 if value > 0 else -1) if value else -32000
    return value


def section_wire(c, env):
    from cec import game, profiles

    b = env.b
    config = env.config(b)
    fen = "r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3"
    white = std_profile("wire-standard", personality_values={"budget_habit": 120, "contempt": 50})
    black = std_profile("wire-binge", talent=profiles.talent_block(2, pack=2, flaw="budget_binge"))
    logs = {"w": env.fresh("tee-w", ".txt"), "b": env.fresh("tee-b", ".txt"), "r": env.fresh("tee-r", ".txt")}
    cmd = {k: env.script("tee", {"command": [env.real_engine], "log": logs[k]}) for k in logs}
    seed = 9_000_000_000_000_000_123
    seed %= 1 << 63
    job = {
        "job_id": "wire",
        "white": {"profile": white, "command": cmd["w"]},
        "black": {"profile": black, "command": cmd["b"]},
        "opening": {"fen": fen},
        "seed": seed,
        "referee_mode": "every_move",
    }
    previous = os.environ.get("CEC_ENGINE")
    os.environ["CEC_ENGINE"] = env.wrapper(cmd["r"])
    try:
        result = game.play_game(job, config)
    finally:
        if previous is None:
            os.environ.pop("CEC_ENGINE", None)
        else:
            os.environ["CEC_ENGINE"] = previous
    c.check("wire/real game finished without engine errors", not result["errors"] and result["attempts"] == 1,
            f"{result['termination']} {result['errors']}")
    budgets = result["budgets"]
    # Expected by hand: White calc 10 -> 30B + 0.5B; Black stage 2 (calc 20 =
    # 1.4x, talent 4x) with budget_binge -> base 168B, increment 0.7B.
    c.equal("wire/budgets of the game", (budgets["white"]["base"], budgets["white"]["inc"], budgets["black"]["base"], budgets["black"]["inc"]),
            (30 * b, b // 2, 168 * b, 7 * b // 10))
    expected_ref = max(8 * b, 4 * ((168 * b + 60 * (7 * b // 10)) // 60))
    c.equal("wire/referee budget = max(8B, 4 x largest per-move average)", budgets["referee_nodes"], expected_ref)

    moves = [m["move"] for m in result["moves"]]
    for side, key, profile in (("w", "white", white), ("b", "black", black)):
        lines = read_log(logs[side])
        sent = [l[2:] for l in lines if l.startswith("> ")]
        first_go = next(i for i, l in enumerate(sent) if l.startswith("go"))
        setup = sent[:first_go]
        c.check(f"wire/{key}: NodeClock is switched on", "setoption name NodeClock value true" in setup, str(setup[:8]))
        c.check(f"wire/{key}: BaseBudget = B", f"setoption name BaseBudget value {b}" in setup, str(setup[:8]))
        c.check(f"wire/{key}: Seed = the game seed", f"setoption name Seed value {seed}" in setup, str(setup[:8]))
        c.check(f"wire/{key}: DrawScore 0", "setoption name DrawScore value 0" in setup, str(setup[:8]))
        prof_lines = [l for l in setup if l.startswith("setoption name Profile value ")]
        sent_profile = json.loads(prof_lines[0][len("setoption name Profile value ") :]) if prof_lines else None
        c.check(f"wire/{key}: the profile is sent unchanged, with its family", sent_profile == profile, str(sent_profile)[:120])
        c.equal(f"wire/{key}: exactly one ucinewgame, before the first position",
                (sent.count("ucinewgame"), any(l.startswith("position") for l in sent[: sent.index("ucinewgame")])), (1, False))
        notes = [l for l in lines if l.startswith("< info string") and ("profile" in l or "clamped" in l or "unknown" in l)]
        c.check(f"wire/{key}: the engine raised no profile or option complaint", not notes, str(notes[:3]))

        remaining = budgets[key]["base"]
        inc = budgets[key]["inc"]
        other_key = "black" if key == "white" else "white"
        habit = -200 if key == "black" else 120
        problems = []
        records = [m for m in result["moves"] if m["side"] == side]
        searches = split_tee(lines)
        if len(searches) != len(records):
            problems.append(f"{len(searches)} searches, {len(records)} move records")
        book_moves = 0
        for (position, go, output), rec in zip(searches, records):
            expected_position = f"position fen {fen}" + (" moves " + " ".join(moves[: rec["ply"] - 1]) if rec["ply"] > 1 else "")
            if position != expected_position:
                problems.append(f"ply {rec['ply']}: position line {position!r}")
            values = _go_values(go)
            mine = ("wtime", "winc") if side == "w" else ("btime", "binc")
            theirs = ("btime", "binc") if side == "w" else ("wtime", "winc")
            if values.get(mine[0]) != remaining or values.get(mine[1]) != inc:
                problems.append(f"ply {rec['ply']}: go {go!r}, expected remaining {remaining} inc {inc}")
            if values.get(theirs[1]) != budgets[other_key]["inc"]:
                problems.append(f"ply {rec['ply']}: opponent increment in {go!r}")
            if not go.startswith("go wtime ") or "nodes" in go.split():
                problems.append(f"ply {rec['ply']}: unexpected go form {go!r}")
            nodes, kind, value, depth, pv, best, strings = last_info(output)
            cp = to_cp(kind, value)
            sign = 1 if side == "w" else -1
            if (rec["move"], rec["nodes"], rec["depth"], rec["score_cp"], rec["pv"]) != (best, nodes, depth, sign * cp, " ".join(pv)):
                problems.append(f"ply {rec['ply']}: record {rec['move']} {rec['nodes']} {rec['score_cp']} v engine {best} {nodes} {cp}")
            allowance = min(remaining, remaining * 40 // (1200 + 3 * habit) + inc)
            if strings.get("book") == "1":
                book_moves += 1
                if nodes != 0 or not rec["book"] or rec["realnodes"] != int(strings["realnodes"]) or rec["realnodes"] > 8 * b:
                    problems.append(f"ply {rec['ply']}: book move nodes {nodes} realnodes {strings.get('realnodes')}")
            elif nodes > allowance:
                problems.append(f"ply {rec['ply']}: {nodes} nodes above the allowance {allowance} (contract item 4)")
            if nodes > remaining:
                problems.append(f"ply {rec['ply']}: {nodes} nodes with {remaining} left")
            if rec["remaining_before"] != remaining:
                problems.append(f"ply {rec['ply']}: remaining_before {rec['remaining_before']} != {remaining}")
            remaining = remaining - nodes + inc
            if rec["remaining"] != remaining:
                problems.append(f"ply {rec['ply']}: remaining {rec['remaining']} != {remaining}")
        c.check(f"wire/{key}: positions, clocks, records and bookkeeping agree with the engine's own output ({len(records)} moves)",
                not problems, "; ".join(problems[:3]))
        expected_book = 4 if key == "white" else 8
        c.equal(f"wire/{key}: number of free opening-knowledge moves (opening 10 -> 4, awakened -> 8)", book_moves, expected_book)

    # Referee process.
    lines = read_log(logs["r"])
    sent = [l[2:] for l in lines if l.startswith("> ")]
    prof_lines = [l for l in sent if l.startswith("setoption name Profile value ")]
    ref_profile = json.loads(prof_lines[0][len("setoption name Profile value ") :]) if prof_lines else {}
    c.check("wire/referee: profile is the alpha-beta referee with the pack of the stage-2 player",
            ref_profile.get("referee") is True and ref_profile.get("family") == "alphabeta"
            and (ref_profile.get("talent") or {}).get("pack_level") == 2, str(ref_profile)[:200])
    c.check("wire/referee: BaseBudget = B", f"setoption name BaseBudget value {b}" in sent, "")
    searches = split_tee(lines)
    problems = []
    seen_nodes = set()
    by_ply = {}
    for index, (position, go, output) in enumerate(searches):
        values = _go_values(go)
        seen_nodes.add(values.get("nodes"))
        if go != f"go nodes {values.get('nodes')}":
            problems.append(f"go form {go!r}")
        if not position.startswith(f"position fen {fen}"):
            problems.append(f"position {position!r}")
        n_moves = len(position.split(" moves ")[1].split()) if " moves " in position else 0
        nodes, kind, value, depth, pv, best, strings = last_info(output)
        if nodes > values.get("nodes"):
            problems.append(f"referee used {nodes} > {values.get('nodes')}")
        side_to_move = "w" if n_moves % 2 == 0 else "b"
        if values.get("nodes") == expected_ref:
            by_ply[n_moves] = (to_cp(kind, value) * (1 if side_to_move == "w" else -1), best)
    # ucinewgame before every search.
    go_idx = [i for i, l in enumerate(sent) if l.startswith("go")]
    for i in go_idx:
        back = [l for l in sent[max(0, i - 3) : i]]
        if "ucinewgame" not in back:
            problems.append("a referee search without ucinewgame before it")
            break
    c.check("wire/referee: every search is 'position fen <opening> moves ...' + 'go nodes N'", not problems, "; ".join(problems[:3]))
    c.check("wire/referee: only the referee budget and 8 x it are used", seen_nodes <= {expected_ref, 8 * expected_ref}, str(seen_nodes))
    wrong = []
    for rec in result["moves"]:
        if rec["ref_cp"] is None:
            continue
        if rec["ply"] in by_ply and (rec["ref_cp"], rec["ref_best"]) != by_ply[rec["ply"]]:
            wrong.append((rec["ply"], rec["ref_cp"], by_ply[rec["ply"]]))
    c.check("wire/referee: stored referee scores are the referee's answers turned to White's view", not wrong, str(wrong[:3]))
    covered = sum(1 for rec in result["moves"] if rec["ref_cp"] is not None)
    c.equal("wire/referee: every move has a referee score in every_move mode", covered, len(result["moves"]))
    # Accuracy loss recomputed from the stored referee scores.
    prev = result["start_ref_cp"]
    bad = []
    for rec in result["moves"]:
        sign = 1 if rec["side"] == "w" else -1
        clamp = lambda v: max(-1000, min(1000, v))  # noqa: E731
        expected = max(0, sign * clamp(prev) - sign * clamp(rec["ref_cp"]))
        if rec["loss_cp"] != expected:
            bad.append((rec["ply"], rec["loss_cp"], expected))
        prev = rec["ref_cp"]
    c.check("wire/accuracy loss = referee value before - after from the mover's view, floored at 0", not bad, str(bad[:3]))

    # A profile without "family": the engine plays baseline (interface
    # document 15.1), so the runner must not budget it as alpha-beta silently.
    cfg2 = env.config(b, budget={"exchange_rate": {"alphabeta": 2.0, "baseline": 1.0, "default": 1.0}})
    nofam = {"name": "nofamily", "abilities": {"calc": 10}}
    log = env.fresh("tee-nofam", ".txt")
    job = {
        "job_id": "nofamily",
        "white": {"profile": nofam, "command": env.script("tee", {"command": [env.real_engine], "log": log})},
        "black": {"profile": std_profile("std")},
        "opening": {"fen": fen},
        "seed": 3,
        "referee_mode": "off",
        "adjudication": {"max_plies": 6},
    }
    try:
        result = game.play_game(job, cfg2)
        played_as = sorted({l.split("family=")[1].split()[0] for l in read_log(log) if "family=" in l and l.startswith("<")})
        factor = result["budgets"]["white"]["factors"]["exchange"]
        c.check(
            "wire/a profile without 'family' gets the budget of the family the engine really plays",
            (played_as == ["baseline"] and factor == 1000) or played_as == ["alphabeta"],
            f"engine played {played_as}, runner applied the exchange rate {factor} permille (alphabeta = 2000, baseline = 1000)",
        )
    except Exception as exc:  # noqa: BLE001
        c.check("wire/a profile without 'family' is refused or completed consistently", "family" in str(exc), str(exc)[:200])


# =============================================================================
# Section: modes (every_move v on_demand v off on real games) + storage
# =============================================================================


def random_jobs(env, count, mode, seed, prefix, talent_permille=300, openings=None, max_stage=3):
    from cec import profiles
    from cec.openings import load_openings
    from cec.seeds import DetRng, derive_seed

    openings = openings or load_openings(env.config().openings_path)
    jobs = []
    for index in range(count):
        rng = DetRng(derive_seed(seed, "checks-draw", index))
        players = []
        for colour in "wb":
            profile = profiles.random_profile(rng, f"rand-{index:03d}-{colour}", "alphabeta", talent_permille)
            talent = profile.get("talent")
            if talent and talent["stage"] > max_stage:
                talent["stage"] = max_stage
                talent["pack_level"] = min(talent["pack_level"], max_stage)
            players.append(profile)
        opening = rng.choice(openings)
        jobs.append(
            {
                "job_id": f"{prefix}/{index:03d}",
                "white": {"profile": players[0]},
                "black": {"profile": players[1]},
                "opening": {"fen": opening["fen"], "id": opening.get("id")},
                "seed": derive_seed(seed, "checks-game", index),
                "referee_mode": mode,
            }
        )
    return jobs


VOLATILE_GAME = ("id", "run_id", "started_at", "wall_ms", "cpu_ms")


def dump_run(db_path, run_name):
    """{job_id: canonical JSON text of everything stored about the game}."""
    from cec.store import Store

    out = {}
    with Store(db_path, readonly=True) as store:
        run = store.get_run(run_name)
        if run is None:
            return out
        for row in store.games(run["id"]):
            game = store.load_game(row["id"])
            for key in VOLATILE_GAME:
                game.pop(key, None)
            out[row["job_id"]] = json.dumps(game, sort_keys=True)
    return out


def storage_problems(db_path, run_name):
    """Integrity problems of a stored run (independent of measure.py)."""
    from cec import game as game_mod
    from cec import profiles
    from cec.store import Store

    problems = []
    with Store(db_path, readonly=True) as store:
        run = store.get_run(run_name)
        for row in store.games(run["id"]):
            job = row["job_id"]
            moves = store.moves(row["id"])
            prefix = len((row["prefix_moves"] or "").split())
            if len(moves) != row["plies"] - prefix:
                problems.append(f"{job}: {len(moves)} move rows, plies {row['plies']}")
            if [m["ply"] for m in moves] != list(range(prefix + 1, prefix + len(moves) + 1)):
                problems.append(f"{job}: ply numbers not contiguous")
            first = row["opening_fen"].split()[1]
            for m in moves:
                expected_side = first if (m["ply"] - 1) % 2 == 0 else ("b" if first == "w" else "w")
                if m["side"] != expected_side:
                    problems.append(f"{job}: side of ply {m['ply']}")
                    break
            winner = {"1-0": "w", "0-1": "b", "1/2-1/2": None}[row["result"]]
            if row["winner"] != winner and not row["armageddon"]:
                problems.append(f"{job}: result {row['result']} with winner {row['winner']}")
            term = row["termination"]
            if term == "checkmate" and moves and winner != moves[-1]["side"]:
                problems.append(f"{job}: checkmate not won by the last mover")
            if term in ("stalemate", "draw_insufficient", "draw_50move", "draw_repetition", "move_cap", "adjudication_draw") and winner is not None and not row["armageddon"]:
                problems.append(f"{job}: {term} with a winner")
            if moves and moves[-1]["san"] and term == "checkmate" and not moves[-1]["san"].endswith("#"):
                problems.append(f"{job}: checkmate without '#' in the last SAN")
            if any(m["san"] is None for m in moves) and term not in ("crash", "no_response", "protocol"):
                problems.append(f"{job}: a move without SAN")
            budgets = json.loads(row["budgets_json"])
            for side, key in (("w", "white"), ("b", "black")):
                digest = row[f"{key}_hash"]
                stored = store.get_profile(digest)
                if stored is None or profiles.profile_hash(stored) != digest:
                    problems.append(f"{job}: {key} profile hash does not resolve")
                if budgets[key].get("clock") != "node_clock":
                    continue
                remaining = budgets[key]["base"]
                used = 0
                for m in moves:
                    if m["side"] != side:
                        continue
                    if m["nodes"] > remaining:
                        problems.append(f"{job}: ply {m['ply']} spent {m['nodes']} with {remaining} left")
                    remaining = remaining - m["nodes"] + budgets[key]["inc"]
                    used += m["nodes"]
                    if m["remaining"] != remaining:
                        problems.append(f"{job}: ply {m['ply']} remaining {m['remaining']} != {remaining}")
                        break
                if row[f"{key}_nodes"] != used:
                    problems.append(f"{job}: {key}_nodes {row[f'{key}_nodes']} != {used}")
                if row[f"{key}_base"] != budgets[key]["base"] or row[f"{key}_inc"] != budgets[key]["inc"]:
                    problems.append(f"{job}: budget columns differ from budgets_json")
            ref = store.get_profile(row["referee_hash"]) if row["referee_hash"] else None
            if ref is None or profiles.profile_hash(ref) != row["referee_hash"]:
                problems.append(f"{job}: referee profile hash does not resolve")
            loaded = store.load_game(row["id"])
            if game_mod.player_fingerprint(loaded) != row["player_fingerprint"]:
                problems.append(f"{job}: stored moves do not reproduce the stored player fingerprint")
            for event in store.events(game_id=row["id"]):
                if not prefix < event["ply"] <= row["plies"]:
                    problems.append(f"{job}: event at ply {event['ply']} outside the game")
            if not row["engine_binary"] or not row["engine_build"]:
                problems.append(f"{job}: no engine build recorded")
            if json.loads(row["adjudication_json"]).get("max_plies") is None:
                problems.append(f"{job}: adjudication settings not stored")
    return problems


def section_modes(c, env):
    from cec.batch import run_batch

    config = env.config(env.b)
    db = env.path("modes.sqlite")
    count = 14
    runs = {}
    for mode in ("every_move", "on_demand", "off"):
        jobs = random_jobs(env, count, mode, 4242, "modes", max_stage=2)
        summary = run_batch(jobs, config, db, f"modes-{mode}", workers=2)
        c.check(f"modes/{mode}: all {count} games played", summary["played"] + summary["skipped"] == count and not summary["failed"],
                str(summary["failures"][:1]))
        runs[mode] = dump_run(db, f"modes-{mode}")
    every = {k: json.loads(v) for k, v in runs["every_move"].items()}
    demand = {k: json.loads(v) for k, v in runs["on_demand"].items()}
    off = {k: json.loads(v) for k, v in runs["off"].items()}
    diffs = []
    terminations = {}
    for job in sorted(every):
        a, b = every[job], demand.get(job)
        terminations[a["termination"]] = terminations.get(a["termination"], 0) + 1
        if b is None:
            diffs.append(f"{job} missing")
            continue
        for key in ("result", "termination", "plies", "winner", "player_fingerprint", "fingerprint", "white_nodes", "black_nodes"):
            if a[key] != b[key]:
                diffs.append(f"{job}: {key} {a[key]!r} (every_move) != {b[key]!r} (on_demand)")
        if a["adjudication_log"] != b["adjudication_log"]:
            diffs.append(f"{job}: adjudication logs differ")
        # Where the on-demand referee was asked it must have said the same.
        for ma, mb in zip(a["moves"], b["moves"]):
            if mb["ref_cp"] is not None and (ma["ref_cp"], ma["ref_best"], ma["ref_nodes"]) != (mb["ref_cp"], mb["ref_best"], mb["ref_nodes"]):
                diffs.append(f"{job}: referee answer differs at ply {ma['ply']}")
                break
    c.check(f"modes/on_demand ends every game exactly where every_move does ({count} real games, {terminations})",
            not diffs, "; ".join(diffs[:3]))
    adjudicated = sum(v for k, v in terminations.items() if k.startswith("adjudication"))
    c.check("modes/the sample contains adjudicated games", adjudicated >= 3, str(terminations))
    calls_every = sum(g["referee_calls"] for g in every.values())
    calls_demand = sum(g["referee_calls"] for g in demand.values())
    c.check("modes/on_demand asks the referee less often", calls_demand < calls_every, f"{calls_demand} v {calls_every}")
    diffs = []
    for job in sorted(every):
        a, o = every[job], off.get(job)
        cols = ("ply", "move", "score_cp", "score_mate", "depth", "nodes", "pv", "remaining", "book", "realnodes")
        ra = [tuple(m[k] for k in cols) for m in a["moves"]]
        ro = [tuple(m[k] for k in cols) for m in o["moves"]]
        if ro[: len(ra)] != ra:
            diffs.append(f"{job}: players differ with the referee off")
        if not a["termination"].startswith("adjudication") and (a["result"], a["termination"], a["plies"]) != (o["result"], o["termination"], o["plies"]):
            diffs.append(f"{job}: unadjudicated game ends differently with the referee off")
    c.check("modes/the players' moves, scores and nodes do not depend on the referee mode", not diffs, "; ".join(diffs[:3]))
    for mode in ("every_move", "on_demand", "off"):
        problems = storage_problems(db, f"modes-{mode}")
        c.check(f"modes/storage integrity of the {mode} run", not problems, "; ".join(problems[:3]))
    events = sum(len(g["events"]) for g in every.values())
    c.check("modes/every_move run stored commentary events", events > 0, "no events in 14 games")
    # The stored events must follow from the stored referee scores and FENs.
    from cec import events as ev

    settings = ev.EventSettings(config.events)
    wrong = []
    for job, g in sorted(every.items()):
        plies = [(m["side"], m["ref_cp"], m["fen"]) for m in g["moves"]]
        again = ev.detect_events(settings, g["start_ref_cp"], g["start_fen"], plies)
        if sorted((e["ply"], e["kind"], e["side"]) for e in again) != sorted((e["ply"], e["kind"], e["side"]) for e in g["events"]):
            wrong.append(job)
    c.check("modes/stored events can be re-derived from the stored referee scores and positions", not wrong, str(wrong[:3]))
    # Blunders by definition: referee value before - after >= 200 from the mover's view, |before| < 500.
    bad = []
    for job, g in sorted(every.items()):
        before = g["start_ref_cp"]
        flagged = {(e["ply"], e["side"]) for e in g["events"] if e["kind"] == "blunder"}
        for m in g["moves"]:
            sign = 1 if m["side"] == "w" else -1
            is_blunder = sign * (before - m["ref_cp"]) >= 200 and abs(before) < 500
            if is_blunder != ((m["ply"], m["side"]) in flagged):
                bad.append((job, m["ply"]))
            before = m["ref_cp"]
    c.check("modes/every move that loses 2 pawns by the referee (and only those) is a blunder candidate", not bad, str(bad[:3]))


# =============================================================================
# Section: determinism (1, 2, 3 workers; interruption and resume) + storage
# =============================================================================


def group_members(pgid):
    """Live processes of a process group: [(pid, command line)]."""
    found = []
    for pid in os.listdir("/proc") if os.path.isdir("/proc") else []:
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/stat", "r") as handle:
                fields = handle.read().rsplit(")", 1)[1].split()
            with open(f"/proc/{pid}/cmdline", "rb") as handle:
                cmd = handle.read().replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:
            continue
        if fields[0] != "Z" and int(fields[2]) == pgid:
            found.append((int(pid), cmd[:90]))
    return found


def stored_games(db_path):
    if not os.path.exists(db_path):
        return 0
    try:
        db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
        try:
            return db.execute("SELECT COUNT(*) FROM games").fetchone()[0]
        finally:
            db.close()
    except sqlite3.Error:
        return 0


def batch_command(jobs_file, db, run, workers, base_budget, extra=()):
    return [PYTHON, "-m", "cec", "batch", jobs_file, "--db", db, "--run", run, "--jobs", str(workers),
            "--base-budget", str(base_budget), "--quiet", *extra]


def section_determinism(c, env):
    b = env.b
    engine_copy = env.path("cec-engine-copy")
    shutil.copy2(env.real_engine, engine_copy)
    environ = dict(os.environ, CEC_ENGINE=engine_copy)
    count = 12
    jobs = random_jobs(env, count, "every_move", 777, "det", max_stage=2)
    jobs_file = env.path("det-jobs.json")
    with open(jobs_file, "w", encoding="utf-8") as handle:
        json.dump(jobs, handle)

    dumps = {}
    for workers in (1, 2, 3):
        db = env.path(f"det-w{workers}.sqlite")
        done = subprocess.run(batch_command(jobs_file, db, "det", workers, b), cwd=LEAGUE, env=environ,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=540)
        c.check(f"determinism/batch with {workers} worker(s) completed", done.returncode == 0, done.stdout.decode()[-300:])
        dumps[workers] = dump_run(db, "det")
        c.equal(f"determinism/{workers} worker(s): {count} games stored", len(dumps[workers]), count)
    for workers in (2, 3):
        differing = [job for job in sorted(dumps[1]) if dumps[1][job] != dumps[workers].get(job)]
        c.check(f"determinism/1 worker and {workers} workers store byte-identical game records", not differing, str(differing[:3]))

    # -- interruption: the whole process group is killed (power cut) ----------
    db = env.path("det-killed.sqlite")
    proc = subprocess.Popen(batch_command(jobs_file, db, "det", 2, b), cwd=LEAGUE, env=environ,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline and proc.poll() is None and stored_games(db) < 4:
        time.sleep(0.1)
    before = stored_games(db)
    finished_early = proc.poll() is not None
    if not finished_early:
        os.killpg(proc.pid, signal.SIGKILL)
    proc.wait()
    time.sleep(0.5)
    c.check("determinism/the batch was killed while games were running", not finished_early and 0 < before < count,
            f"finished early: {finished_early}, {before} games stored")
    c.check("determinism/nothing of the killed batch survives", not group_members(proc.pid), str(group_members(proc.pid)))
    after_kill = stored_games(db)
    done = subprocess.run(batch_command(jobs_file, db, "det", 2, b), cwd=LEAGUE, env=environ,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=540)
    text = done.stdout.decode()
    c.check("determinism/resume after the kill completes", done.returncode == 0 and f"{after_kill} skipped" in text, text[-300:])
    resumed = dump_run(db, "det")
    differing = [job for job in sorted(dumps[1]) if dumps[1][job] != resumed.get(job)]
    c.check(f"determinism/killed after {after_kill} games and resumed: records byte-identical to the uninterrupted run",
            len(resumed) == count and not differing, str(differing[:3]))
    problems = storage_problems(db, "det")
    c.check("determinism/storage integrity after kill and resume", not problems, "; ".join(problems[:3]))

    # -- only the parent dies (kill -9 of the runner, not of the group) ---------
    db2 = env.path("det-orphans.sqlite")
    proc = subprocess.Popen(batch_command(jobs_file, db2, "det", 2, b), cwd=LEAGUE, env=environ,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline and proc.poll() is None and stored_games(db2) < 2:
        time.sleep(0.1)
    if proc.poll() is None:
        os.kill(proc.pid, signal.SIGKILL)
    proc.wait()
    time.sleep(20)
    orphans = group_members(proc.pid)
    c.check("determinism/after kill -9 of the runner alone no worker or engine process stays behind (20 s later)",
            not orphans, f"{len(orphans)} left: {orphans[:4]}")
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass

    # -- a resumed run must not silently continue under another configuration ---
    db3 = env.path("det-mixed.sqlite")
    half = env.path("det-jobs-half.json")
    with open(half, "w", encoding="utf-8") as handle:
        json.dump(jobs[:3], handle)
    more = env.path("det-jobs-more.json")
    with open(more, "w", encoding="utf-8") as handle:
        json.dump(jobs[:6], handle)
    subprocess.run(batch_command(half, db3, "det", 2, b), cwd=LEAGUE, env=environ, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=300)
    done = subprocess.run(batch_command(more, db3, "det", 2, b * 2), cwd=LEAGUE, env=environ,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
    db = sqlite3.connect(db3)
    budgets = sorted({row[0] for row in db.execute("SELECT base_budget FROM games")})
    run_b = db.execute("SELECT base_budget FROM runs").fetchone()[0]
    db.close()
    c.check(
        "determinism/a run resumed with another B is refused (or at least not mixed silently)",
        len(budgets) == 1,
        f"exit {done.returncode}; one run now holds games with B = {budgets}, runs.base_budget says {run_b}; "
        f"output: {done.stdout.decode().strip()[-120:]}",
    )


# =============================================================================
# Section: stockfish (adapter plays legal games and applies UCI_Elo)
# =============================================================================


def section_stockfish(c, env):
    from cec import stockfish
    from cec.batch import run_batch
    from cec.config import ConfigError
    from cec.store import Store

    config = env.config(env.b)
    if not stockfish.stockfish_available(config):
        c.note("stockfish: not installed, section skipped")
        return
    c.check("stockfish/version is reported", "Stockfish" in (stockfish.stockfish_version(config) or ""), str(stockfish.stockfish_version(config)))
    for bad in (1319, 3191):
        try:
            stockfish.stockfish_player(config, bad)
            c.check(f"stockfish/UCI_Elo {bad} is refused", False, "accepted")
        except ConfigError:
            c.check(f"stockfish/UCI_Elo {bad} is refused", True)

    log = env.fresh("tee-sf", ".txt")
    sf = stockfish.stockfish_player(config, 1500, nodes=1500)
    sf["command"] = env.script("tee", {"command": [config.stockfish_path], "log": log})
    std = {"profile": std_profile("standard")}
    opening = "rnbqkb1r/pppppppp/5n2/8/3P4/8/PPP1PPPP/RNBQKBNR w KQkq - 1 2"
    jobs = [
        {"job_id": "sf/a", "white": std, "black": sf, "opening": {"fen": opening}, "seed": 1, "referee_mode": "on_demand"},
        {"job_id": "sf/b", "white": sf, "black": std, "opening": {"fen": opening}, "seed": 2, "referee_mode": "on_demand"},
    ]
    db = env.path("sf.sqlite")
    summary = run_batch(jobs, config, db, "sf", workers=1)
    c.check("stockfish/two games against UCI_Elo 1500 were played", summary["played"] == 2 and not summary["failed"], str(summary["failures"]))
    with Store(db, readonly=True) as store:
        games = store.games(store.get_run("sf")["id"])
        errors = store.errors(run_id=store.get_run("sf")["id"])
        idents = [store.get_profile(g["black_hash"] if g["job_id"] == "sf/a" else g["white_hash"]) for g in games]
    c.check("stockfish/no illegal move, crash or time-out", not errors and all(g["termination"] not in ("illegal_move", "crash", "no_response", "protocol", "budget") for g in games),
            str([(g["job_id"], g["termination"]) for g in games]))
    c.check("stockfish/the stored identity names the UCI_Elo and the node count",
            all(i and i.get("options", {}).get("UCI_Elo") == 1500 and i.get("nodes_per_move") == 1500 for i in idents), str(idents)[:200])
    problems = storage_problems(db, "sf")
    c.check("stockfish/storage integrity of the Stockfish games", not problems, "; ".join(problems[:3]))
    lines = read_log(log)
    sent = [l[2:] for l in lines if l.startswith("> ")]
    first_go = next((i for i, l in enumerate(sent) if l.startswith("go")), len(sent))
    setup = sent[:first_go]
    c.check("stockfish/UCI_LimitStrength and UCI_Elo are set before the first search",
            "setoption name UCI_LimitStrength value true" in setup and "setoption name UCI_Elo value 1500" in setup, str(setup))
    c.check("stockfish/one thread and the configured hash", "setoption name Threads value 1" in setup and "setoption name Hash value 16" in setup, str(setup))
    c.check("stockfish/every search is 'go nodes 1500'", all(l == "go nodes 1500" for l in sent if l.startswith("go")), "")
    c.check("stockfish/Stockfish accepted every option", not any("No such option" in l for l in lines), "")

    # Behaviour: limited strength must really be weaker at the same node count.
    weak = stockfish.stockfish_player(config, 1320, nodes=3000)
    full = stockfish.stockfish_player(config, None, nodes=3000)
    from cec.openings import load_openings

    openings = load_openings(config.openings_path)
    jobs = []
    for index in range(6):
        opening = openings[index // 2]
        white, black = (weak, full) if index % 2 == 0 else (full, weak)
        jobs.append({"job_id": f"sfsf/{index}", "white": white, "black": black, "opening": {"fen": opening["fen"]},
                     "seed": index, "referee_mode": "on_demand", "meta": {"weak": "w" if index % 2 == 0 else "b"}})
    db2 = env.path("sfsf.sqlite")
    summary = run_batch(jobs, config, db2, "sfsf", workers=2)
    points = 0.0
    with Store(db2, readonly=True) as store:
        games = store.games(store.get_run("sfsf")["id"])
        for g in games:
            weak_white = json.loads(g["meta_json"])["weak"] == "w"
            score_white = {"1-0": 1.0, "0-1": 0.0, "1/2-1/2": 0.5}[g["result"]]
            points += (1.0 - score_white) if weak_white else score_white
        terms = [g["termination"] for g in games]
    c.check("stockfish/full strength beats UCI_Elo 1320 at equal nodes (>= 5 of 6 points)", len(games) == 6 and points >= 5.0,
            f"{points} of {len(games)}; {terms}")


# =============================================================================
# Section: elo (hand-computed cases and a simulation of the pair interval)
# =============================================================================


def section_elo(c, env):
    from cec import elo

    def close(a, b, tol):
        return a is not None and abs(a - b) <= tol

    c.check("elo/expected score at 0, 100, 200, 400", all(close(elo.expected_score(d), e, 1e-4) for d, e in
            ((0, 0.5), (100, 0.6401), (200, 0.7597), (400, 0.9091), (-100, 0.3599))), "")
    c.check("elo/76% is 200 Elo", close(elo.elo_from_score(0.76), 200.24, 0.01), str(elo.elo_from_score(0.76)))
    c.check("elo/score <-> Elo round trip", all(close(elo.elo_from_score(elo.expected_score(d)), d, 1e-6) for d in (-350, -40, 0, 75, 600)), "")
    # Four colour-swapped pairs, by hand: pair means .75, 1, .25, .75.
    stats = elo.match_stats([[1, 0.5], [1, 1], [0.5, 0], [1, 0.5]])
    c.equal("elo/match: W-D-L and points", (stats["wins"], stats["draws"], stats["losses"], stats["points"], stats["games"], stats["pairs"]), (4, 3, 1, 5.5, 8, 4))
    c.check("elo/match: score 0.6875", close(stats["score"], 0.6875, 1e-12), str(stats["score"]))
    c.check("elo/match: pair standard error sqrt(0.296875/3/4) = 0.157288", close(stats["se"], 0.157288, 1e-6), str(stats["se"]))
    c.check("elo/match: Elo +136.97", close(stats["elo"], 136.97, 0.01), str(stats["elo"]))
    se_exact = math.sqrt(0.296875 / 3 / 4)
    lo, hi = 0.6875 - 1.959963984540054 * se_exact, 0.6875 + 1.959963984540054 * se_exact
    c.check("elo/match: interval is the score interval mapped to Elo",
            close(stats["elo_lo"], -400 * math.log10(1 / lo - 1), 0.01) and (hi >= 1 or close(stats["elo_hi"], -400 * math.log10(1 / hi - 1), 0.01)),
            f"{stats['elo_lo']} {stats['elo_hi']}")
    # Perfectly anti-correlated pairs carry no noise; identical pairs double it.
    anti = elo.match_stats([[1, 0]] * 50)
    same = elo.match_stats([[1, 1]] * 25 + [[0, 0]] * 25)
    c.check("elo/pairs that always split 1-1 give a zero-width interval", close(anti["se"], 0.0, 1e-12), str(anti["se"]))
    naive = math.sqrt(0.25 / 100)
    c.check("elo/pairs that always go 2-0 or 0-2 give sqrt(2) x the naive error", close(same["se"] / naive, math.sqrt(2) * math.sqrt(50 / 49) , 0.01), str(same["se"] / naive))
    lo, hi = elo.wilson_interval(50, 100)
    c.check("elo/Wilson interval 50/100 = 40.4%..59.6%", close(lo, 0.4038, 0.0005) and close(hi, 0.5962, 0.0005), f"{lo} {hi}")
    lo, hi = elo.wilson_interval(0, 100)
    c.check("elo/Wilson interval 0/100 = 0..3.7%", lo == 0.0 and close(hi, 0.0370, 0.0005), f"{lo} {hi}")

    # Simulation: opening pairs with a shared opening effect. The interval
    # must cover the true expected score in about 95% of the matches.
    rng = random.Random(20261129)

    def simulate(model, pairs=200):
        clusters = []
        for _ in range(pairs):
            if model == "colour":      # the opening favours White: anti-correlated scores of A
                bias = rng.uniform(-0.3, 0.3)
                probs = [(0.45 + bias, 0.25), (0.45 - bias, 0.25)]
            else:                      # sharp or dull opening: correlated scores of A
                sharp = rng.random() < 0.5
                probs = [(0.75, 0.05)] * 2 if sharp else [(0.15, 0.8)] * 2
            scores = []
            for win, draw in probs:
                x = rng.random()
                scores.append(1.0 if x < win else (0.5 if x < win + draw else 0.0))
            clusters.append(scores)
        return clusters

    for model, truth in (("colour", 0.45 + 0.125), ("sharp", (0.775 + 0.55) / 2)):
        cover_pair = cover_naive = 0
        runs = 1500
        for _ in range(runs):
            clusters = simulate(model)
            st = elo.match_stats(clusters)
            if st["score_lo"] <= truth <= st["score_hi"]:
                cover_pair += 1
            flat = [x for pair in clusters for x in pair]
            mean = sum(flat) / len(flat)
            var = sum((x - mean) ** 2 for x in flat) / (len(flat) - 1) / len(flat)
            if abs(mean - truth) <= 1.959964 * math.sqrt(var):
                cover_naive += 1
        c.check(f"elo/simulation ({model}): the pair interval covers the truth in 93..97% of {runs} matches",
                0.93 <= cover_pair / runs <= 0.97, f"pair {cover_pair / runs:.3f}, game-level {cover_naive / runs:.3f}")
        c.note(f"elo simulation ({model}): pair-level coverage {cover_pair / runs:.3f}, game-level coverage {cover_naive / runs:.3f}")

    # Rating against anchors.
    fit = elo.fit_against_anchors([{"anchor": 1900, "points": 64, "games": 100, "se": None}])
    c.check("elo/anchor fit: 64% against 1900 is 1900 + 99.95", close(fit["elo"], 1999.95, 0.05), str(fit["elo"]))
    fit = elo.fit_against_anchors([{"anchor": 1800, "points": 64.0065, "games": 100, "se": None}, {"anchor": 2000, "points": 35.9935, "games": 100, "se": None}])
    c.check("elo/anchor fit: 64% against 1800 and 36% against 2000 is 1900", close(fit["elo"], 1900.0, 0.1), str(fit["elo"]))
    c.check("elo/anchor fit: standard error 1 / (c sqrt(sum n e (1-e))) = 25.59", close(fit["se"], 25.59, 0.05), str(fit["se"]))
    # Rating fit of several players.
    fit = elo.fit_ratings([("A", "B", 64, 0, 36)], anchor="B")
    c.check("elo/rating fit of two players: 64% is +99.95", close(fit["ratings"]["A"], 99.95, 0.05), str(fit["ratings"]))
    c.check("elo/rating fit: standard error 36.19 without draws", close(fit["se"]["A"], 36.19, 0.05), str(fit["se"]))
    fit = elo.fit_ratings([("A", "B", 28, 72, 0)], anchor="B")
    c.check("elo/rating fit: draws shrink the standard error to 16.93", close(fit["ratings"]["A"], 99.95, 0.05) and close(fit["se"]["A"], 16.93, 0.05), str(fit["se"]))
    fit = elo.fit_ratings([("A", "B", 640, 0, 360), ("B", "C", 640, 0, 360)], anchor="C")
    c.check("elo/rating fit: a chain of two 64% steps is +199.9", close(fit["ratings"]["A"], 199.9, 0.1), str(fit["ratings"]))
    diff, se = elo.rating_difference(fit, "A", "C")
    c.check("elo/rating fit: errors of chained steps add in quadrature (16.19)", close(se, math.sqrt(2) * 11.445, 0.05), str(se))
    fit = elo.fit_ratings([("A", "B", 10, 0, 0)], anchor="B", prior_games=0.5)
    c.check("elo/rating fit: a 10-0 score stays finite with the prior", abs(fit["ratings"]["A"]) < 4000 and fit["ratings"]["A"] > 400, str(fit["ratings"]))


# =============================================================================
# Section: openings (generator and the shipped provisional set)
# =============================================================================


class _RefereeProbe:
    """A referee process of our own, to re-score positions independently."""

    def __init__(self, env, base_budget):
        from cec import game
        from cec.uci import UciEngine

        self.config = env.config(base_budget)
        self.engine = UciEngine([env.real_engine], name="probe")
        self.engine.start()
        profile = {"name": "referee", "family": "alphabeta", "referee": True}
        game._configure_cec(self.engine, self.config, profile, 0, base_budget, 0, {})

    def score(self, moves, nodes):
        self.engine.new_game()
        self.engine.set_position(None, moves)
        return self.engine.go(f"nodes {nodes}", timeout=120).cp

    def legal(self, moves):
        self.engine.set_position(None, moves)
        return self.engine.legal(), self.engine.status()

    def close(self):
        self.engine.close()


def opening_problems(openings, keep_abs=50, min_plies=4, max_plies=8):
    import chess

    problems = []
    keys = set()
    for o in openings:
        moves = (o.get("moves") or "").split()
        board = chess.Board()
        try:
            for uci in moves:
                board.push_uci(uci)
        except ValueError:
            problems.append(f"opening {o.get('id')}: illegal move in {o.get('moves')}")
            continue
        if board.fen().split()[:3] != o["fen"].split()[:3] or board.fen().split()[4:] != o["fen"].split()[4:]:
            problems.append(f"opening {o.get('id')}: FEN does not follow from its moves")
        if not min_plies <= len(moves) <= max_plies or o.get("plies") != len(moves):
            problems.append(f"opening {o.get('id')}: {len(moves)} plies")
        # Spec: "4~8수(백·흑 각 2~4번)": both sides have moved equally often.
        if len(moves) % 2 or o["fen"].split()[1] != "w":
            problems.append(f"opening {o.get('id')}: {len(moves)} plies is not the same number of moves by both sides")
        if o.get("ref_cp") is None or abs(o["ref_cp"]) > keep_abs:
            problems.append(f"opening {o.get('id')}: referee score {o.get('ref_cp')}")
        key = " ".join(o["fen"].split()[:4])
        if key in keys:
            problems.append(f"opening {o.get('id')}: duplicate position")
        keys.add(key)
        if board.is_game_over():
            problems.append(f"opening {o.get('id')}: finished position")
    return problems


def section_openings(c, env):
    from cec import openings as op

    b = 300
    config = env.config(b)
    sets = {}
    for label, seed, workers in (("a", 11, 1), ("b", 11, 2), ("c", 12, 1)):
        sets[label] = op.generate_set(config, 12, seed, workers=workers)
        path = env.path(f"openings-{label}.json")
        op.save_set(sets[label], path)
        sets[label + "_text"] = open(path, encoding="utf-8").read()
    a = sets["a"]
    c.equal("openings/the generator returns the requested number", len(a["openings"]), 12)
    c.check("openings/same seed, 1 worker v 2 workers: byte-identical file", sets["a_text"] == sets["b_text"], "files differ")
    c.check("openings/another seed gives another set", [o["fen"] for o in a["openings"]] != [o["fen"] for o in sets["c"]["openings"]], "")
    problems = opening_problems(a["openings"])
    c.check("openings/generated set: legal lines of 4..8 plies, no duplicate, referee score within +-0.50", not problems, "; ".join(problems[:3]))
    c.check("openings/generated by the alpha-beta referee and stamped with seed and build",
            a["meta"].get("referee_family") == "alphabeta" and a["meta"].get("seed") == 11 and a["meta"].get("engine_binary"), str(a["meta"])[:200])
    # Independent re-scoring: every chosen move is within 0.30 of the best
    # child score, and the stored final score is the referee's.
    probe = _RefereeProbe(env, b)
    try:
        child_nodes, final_nodes = a["meta"]["child_nodes"], a["meta"]["final_nodes"]
        # Candidate moves are scored with the referee budget (8B), like the
        # final position: the spec picks among the moves within 0.3 pawns of
        # the best "by the referee's evaluation". (The configuration used 2B
        # for the candidates until the milestone 2 verification.)
        c.equal("openings/child and final budgets are both the referee budget 8B", (child_nodes, final_nodes), (8 * b, 8 * b))
        wrong = []
        for o in a["openings"][:6]:
            moves = o["moves"].split()
            for i, chosen in enumerate(moves):
                legal, _ = probe.legal(moves[:i])
                scores = {}
                for move in legal:
                    line = moves[:i] + [move]
                    _, status = probe.legal(line)
                    scores[move] = 32000 if status == "checkmate" else (0 if status != "ongoing" else -probe.score(line, child_nodes))
                if scores[chosen] < max(scores.values()) - 30:
                    wrong.append((o["id"], i, chosen, scores[chosen], max(scores.values())))
            final = probe.score(moves, final_nodes)
            final = final if len(moves) % 2 == 0 else -final
            if final != o["ref_cp"]:
                wrong.append((o["id"], "final", final, o["ref_cp"]))
        c.check("openings/every move is within 0.30 of the best by an independent referee, final score as stored", not wrong, str(wrong[:3]))
    finally:
        probe.close()

    # Duplicates: with a window of 0 the lines of one length are (nearly)
    # always the same, so later attempts must be rejected as duplicates. The
    # attempts are read back from the partial file and merged again here.
    narrow = env.config(b, openings={"candidate_window_cp": 0})
    attempts_file = env.path("openings-narrow.partial")
    dedup = op.generate_set(narrow, 4, 5, workers=1, max_attempts=80, partial_path=attempts_file)
    attempts = [json.loads(line) for line in read_log(attempts_file)[1:]]
    attempts.sort(key=lambda item: item["index"])
    expected, seen_keys, duplicates = [], set(), 0
    for item in attempts:
        if len(expected) == 4:
            break
        if not item["kept"]:
            continue
        if item["key"] in seen_keys:
            duplicates += 1
            continue
        seen_keys.add(item["key"])
        expected.append(item["fen"])
    c.check("openings/equal positions are kept once (first attempt wins, later ones are rejected)",
            [o["fen"] for o in dedup["openings"]] == expected and dedup["meta"]["rejected_duplicate"] == duplicates,
            f"kept {[o['attempt'] for o in dedup['openings']]}, duplicates {dedup['meta']['rejected_duplicate']} v {duplicates}")
    if duplicates == 0:
        c.note("openings: the window-0 run produced no duplicate attempt; the duplicate rule was not exercised")
    # An interrupted generation continues from its partial file with the same result.
    partial = env.path("openings.partial")
    first = op.generate_set(config, 6, 21, workers=1, partial_path=partial)
    lines = read_log(partial)
    with open(partial, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines[: 1 + max(1, (len(lines) - 1) // 2)]) + "\n")
    second = op.generate_set(config, 6, 21, workers=2, partial_path=partial)
    c.check("openings/resumed from a half-written partial file: same set", first["openings"] == second["openings"], "sets differ")

    # The shipped provisional set.
    shipped = op.load_set(config.openings_path)
    meta = shipped.get("meta", {})
    c.check("openings/shipped set holds at least 200 openings", len(shipped["openings"]) >= 200, str(len(shipped["openings"])))
    problems = opening_problems(shipped["openings"])
    c.check("openings/shipped set: legal lines of 4..8 plies, no duplicate, stored score within +-0.50", not problems, "; ".join(problems[:3]))
    from cec.build import file_sha256

    checked_by = meta.get("verified_binary") or meta.get("engine_binary")
    c.check("openings/shipped set was generated or verified by the alpha-beta referee of the current engine build",
            meta.get("referee_family") == "alphabeta" and checked_by == file_sha256(env.real_engine),
            f"referee_family={meta.get('referee_family')}, checked with {str(checked_by)[:12]} (current {file_sha256(env.real_engine)[:12]})")
    # How many of the shipped openings does the real referee accept?
    b_real = int(meta.get("base_budget", 20000))
    probe = _RefereeProbe(env, b_real)
    try:
        outside = []
        worst = 0
        for o in shipped["openings"]:
            moves = o["moves"].split()
            cp = probe.score(moves, 8 * b_real)
            cp = cp if len(moves) % 2 == 0 else -cp
            worst = max(worst, abs(cp))
            if abs(cp) > 50:
                outside.append((o["id"], cp))
        c.check("openings/shipped set: the alpha-beta referee (8B) scores every opening within +-0.50",
                not outside, f"{len(outside)} of {len(shipped['openings'])} outside, worst {worst} cp, e.g. {outside[:5]}")
    finally:
        probe.close()


# =============================================================================
# Section: tools (tools/m2_*.py at toy size with the alpha-beta family)
# =============================================================================


def run_tool(env, name, args, db=None, report=None, timeout=540, config=None):
    db = db or env.path(f"tool-{name}.sqlite")
    report = report or env.path(f"tool-{name}.md")
    command = [PYTHON, os.path.join(ROOT, "tools", f"m2_{name}.py"), "--jobs", "2", "--db", db, "--report", report,
               "--quiet", "--date", "2026-11-29", *args]
    if config:
        command += ["--config", config]
    done = subprocess.run(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
    text = open(report, encoding="utf-8").read() if os.path.exists(report) else ""
    return done.returncode, done.stdout.decode("utf-8", "replace"), text, db


def section_tools(c, env):
    from cec.batch import run_batch

    b = 300
    plans = [
        # Six clean games are a partial run (exit 3): the condition itself is
        # 5,000 games at league budget and the tool no longer calls less a pass.
        ("stability", ["--base-budget", str(b), "--games", "6", "--check-allowance"], (3,)),
        ("repro", ["--base-budget", str(b), "--games", "3"], (0,)),
        ("sensitivity", ["--base-budget", str(b), "--abilities", "focus", "--games", "4"], (0,)),
        ("band", ["--base-budget", str(b), "--games", "12"], (0,)),
        ("talent", ["--base-budget", str(b), "--stages", "2", "--flaws", "none", "--games", "4", "--probe", "2", "--rung-max", "2"], (0, 1)),
        ("bcal", ["--b-list", str(b), "--elos", "1500", "--games", "2", "--sf-nodes", "500"], (0,)),
    ]
    texts = {}
    for name, args, ok_codes in plans:
        code, out, text, db = run_tool(env, name, args)
        texts[name] = text
        c.check(f"tools/m2_{name}.py runs with the alpha-beta family (toy size)", code in ok_codes and text, f"exit {code}: {out[-300:]}")
        head = all(word in text for word in ("엔진 빌드 해시", "기준 예산 B", "가문 환율", "판 수"))
        c.check(f"tools/m2_{name}.py report states build hash, B, exchange rates and game count", head, text[:300])
    for name in ("sensitivity", "band", "talent", "bcal"):
        c.check(f"tools/m2_{name}.py report carries 95% intervals", "95%" in texts[name] and "[" in texts[name], "")
    code, out, text, db = run_tool(
        env, "referee",
        ["--base-budget", str(b), "--games", "4", "--resign-sample", "6", "--draw-sample", "3",
         "--sources", ",".join(env.path(f"tool-{n}.sqlite") for n in ("band", "stability", "sensitivity"))],
    )
    c.check("tools/m2_referee.py runs with the alpha-beta family (toy size)", code in (0, 1) and text, f"exit {code}: {out[-300:]}")
    # Spec: 500 resignations and 200 draw adjudications. Six and none must not read as a pass.
    c.check("tools/m2_referee.py does not report success on 6 of 500 resignations and 0 of 200 draws",
            code != 0, f"exit {code}; conclusion: " + " / ".join(l for l in text.splitlines() if l.startswith("- 기권") or l.startswith("- 무승부"))[:300])
    # Spec measurement rule: an interval that straddles a criterion line
    # (40 or 250 Elo) doubles the match, up to 1,600 games and up to two
    # games per opening. A row that still says "straddles" must therefore
    # stand at that ceiling, never at the 4 games the tool was started with.
    row = next((l for l in texts["sensitivity"].splitlines() if l.startswith("| 집중력 |")), "")
    cells = [cell.strip() for cell in row.split("|")]
    games_played = int(cells[2].split("(")[-1].split("판")[0]) if len(cells) > 2 and "판" in cells[2] else 0
    from cec import measure as measure_mod
    from cec import openings as openings_mod

    ceiling = measure_mod.max_match_games(openings_mod.load_openings(config=env.config(b)))
    straddles = any(word in row for word in ("걸침", "걸친", "걸쳤"))
    c.check("tools/m2_sensitivity.py extends a 1-v-20 match while its 95% interval straddles a criterion line",
            games_played >= 4 and (not straddles or games_played >= ceiling - ceiling % 2),
            f"{games_played} games, ceiling {ceiling}: {row}")
    c.check("tools/m2_sensitivity.py does not call a cell passed while its interval straddles a line below the ceiling",
            not ("통과" in cells[-2] and straddles and games_played < measure_mod.MAX_MATCH_GAMES and "그 값으로 판정" not in row)
            if len(cells) > 2 else False, row)
    c.check("tools/m2_referee.py report states build hash, B, exchange rates and game count",
            all(word in text for word in ("엔진 빌드 해시", "기준 예산 B", "가문 환율", "판 수")), text[:300])

    # -- defect probes -----------------------------------------------------------
    # 1. m2_talent.py: after the stage-2 multiplier is changed in the
    #    configuration (the step its own calibration report asks for), the
    #    ladder must be measured again, not served from the old games.
    with open(os.path.join(ROOT, "config", "league.toml"), "r", encoding="utf-8") as handle:
        toml = handle.read()
    shipped = re.search(r"\[talent\.budget_mult\.alphabeta\]\nstage1 = [0-9.]+\nstage2 = ([0-9.]+)", toml)
    new_value = "2.0" if shipped is None or float(shipped.group(1)) != 2.0 else "3.0"
    changed = re.sub(r"(\[talent\.budget_mult\.alphabeta\]\nstage1 = [0-9.]+\nstage2 = )([0-9.]+)",
                     lambda m: m.group(1) + new_value, toml, count=1)
    if changed == toml:
        c.note("tools: could not patch the stage-2 multiplier in a copy of league.toml; probe skipped")
    else:
        cfg_path = env.path("league-stage2-x2.toml")
        with open(cfg_path, "w", encoding="utf-8") as handle:
            handle.write(changed)
        args = ["--base-budget", str(b), "--stages", "2", "--flaws", "none", "--games", "4", "--probe", "2", "--rung-max", "2"]
        db = env.path("tool-talent.sqlite")
        before = stored_games(db)
        report2 = env.path("tool-talent-x2.md")
        code, out, text, _ = run_tool(env, "talent", args, db=db, report=report2, config=cfg_path)
        after = stored_games(db)
        con = sqlite3.connect(db)
        factors = sorted({json.loads(row[0])[side]["factors"]["talent"]
                          for row in con.execute("SELECT budgets_json FROM games WHERE job_id LIKE 'talent/s2-none%'")
                          for side in ("white", "black")} - {1000})
        con.close()
        want = int(round(float(new_value) * 1000))
        says_new = f"2차 {float(new_value):g}배" in text
        c.check(
            "tools/m2_talent.py measures again after the stage-2 multiplier changed in the configuration",
            after > before and want in factors,
            f"new games: {after - before}; talent factors of the games behind the report: {factors} permille "
            f"(expected {want}); report header says '2차 {float(new_value):g}배': {says_new}",
        )

    # 2. m2_referee.py: the flip sample must hold distinct adjudicated games.
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import m2_referee

    db = env.path("twice.sqlite")
    config = env.config(b)
    for run in ("first", "second"):
        run_batch(random_jobs(env, 6, "on_demand", 99, "dup", max_stage=1), config, db, run, workers=2)
    found, duplicates, _ = m2_referee.collect_adjudicated([db], env.path("none.sqlite"))
    distinct = {(item["opening_fen"], tuple(item["moves"])) for item in found}
    c.check(
        "tools/m2_referee.py: the pool of adjudicated games holds each game once (two runs of the same games)",
        len(found) == len(distinct) and duplicates == len(found),
        f"{len(found)} sample candidates, {len(distinct)} distinct games, {duplicates} duplicates left out",
    )


# =============================================================================
# main
# =============================================================================

SECTIONS = {}


def register(name, func):
    SECTIONS[name] = func


register("budget", section_budget)
register("adjudication", section_adjudication)
register("faults", section_faults)
register("events", section_events)
register("wire", section_wire)
register("modes", section_modes)
register("determinism", section_determinism)
register("stockfish", section_stockfish)
register("elo", section_elo)
register("openings", section_openings)
register("tools", section_tools)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--fake", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--script", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--only", default=None, help="comma-separated sections")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--base-budget", type=int, default=1000, help="B of the real-engine games (default 1000)")
    parser.add_argument("--keep", default=None, help="keep the scratch files in this directory")
    args = parser.parse_args(argv)
    if args.fake:
        return fake_main(args.fake, args.script)
    if args.list:
        print("\n".join(SECTIONS))
        return 0
    wanted = [s.strip() for s in args.only.split(",")] if args.only else list(SECTIONS)
    for name in wanted:
        if name not in SECTIONS:
            parser.error(f"unknown section {name!r}")
    tmp = args.keep or tempfile.mkdtemp(prefix="cec-runner-checks-")
    os.makedirs(tmp, exist_ok=True)
    checks = Checks()
    env = Env(tmp, args.base_budget)
    started = time.monotonic()
    try:
        for name in wanted:
            print(f"== {name} ==", flush=True)
            t0 = time.monotonic()
            try:
                SECTIONS[name](checks, env)
            except Exception as exc:  # noqa: BLE001 - report and go on
                import traceback

                traceback.print_exc()
                checks.check(f"{name}/section completed", False, f"{type(exc).__name__}: {exc}")
            print(f"-- {name}: {time.monotonic() - t0:.1f}s", flush=True)
    finally:
        if not args.keep:
            shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{checks.passed} passed, {len(checks.failed)} failed in {time.monotonic() - started:.1f}s")
    for name, detail in checks.failed:
        print(f"  FAIL {name}: {detail}")
    return min(100, len(checks.failed))


if __name__ == "__main__":
    sys.exit(main())
