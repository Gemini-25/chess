#!/usr/bin/env python3
"""Builds the fixed table that converts the MCTS family's reported score to
the referee's scale (reports/m3-decisions.md, decision 5 (a); docs/m3-families.md
7.8), and writes it into `engine/src/family/mcts/report.rs`.

    python3 tools/gen_mcts_report_table.py --fit --source data/m3/screen.sqlite [--tune SPEC]
    python3 tools/gen_mcts_report_table.py --check     # exit 1 unless the source table is valid

Development tool (floating point only here). `--fit` picks --positions
positions from the games of league-runner databases (every 6th ply from
ply 12 on, at most --per-game per game, sorted by a hash of the FEN), asks
the standard MCTS player (opening knowledge 1, seed 1; the release binary
or, with --tune, the screening build with that `Tune` value, whose table is
switched off by `mcts.report=0`) for its score at `go nodes --nodes` after
`ucinewgame`, and the referee for its score at --referee-nodes. Positions
where either side reports a mate are left out. Both scores are turned to
the side of the MCTS score (|x|, the referee's sign follows), binned by the
MCTS score, and each bin with at least --min-bin positions gives one knot
(median MCTS score, median referee score). The knots are made increasing
(pool-adjacent violators, then at least +1 per knot) and start at (0, 0).
The engine interpolates between knots, goes on with slope 1 beyond the
last knot (the referee's scores flatten out where the fit has few
positions) up to the evaluation limit and mirrors negative scores (odd
function).

`--check` verifies that the table in the source is strictly increasing in
both coordinates, starts at (0, 0) and stays within the evaluation limit.
"""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import statistics
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE = os.path.join(ROOT, "engine", "src", "family", "mcts", "report.rs")
BEGIN = "// BEGIN GENERATED REPORT TABLE (tools/gen_mcts_report_table.py)\n"
END = "// END GENERATED REPORT TABLE\n"
EVAL_LIMIT = 20_000
BIN_EDGES = [0, 20, 40, 60, 80, 100, 130, 160, 200, 250, 300, 360, 430, 520, 620, 750, 900, 1100, 1400, 1800,
             2400, 3200, 5000, EVAL_LIMIT + 1]


def read_table(text):
    block = text[text.index(BEGIN) + len(BEGIN):text.index(END)]
    pairs = re.findall(r"\(\s*(-?\d+)\s*,\s*(-?\d+)\s*\)", block)
    return [(int(a), int(b)) for a, b in pairs]


def check(table):
    problems = []
    if not table or table[0] != (0, 0):
        problems.append("the table must start at (0, 0)")
    for (x0, y0), (x1, y1) in zip(table, table[1:]):
        if not (x1 > x0 and y1 > y0):
            problems.append(f"not strictly increasing at ({x0}, {y0}) -> ({x1}, {y1})")
    for x, y in table:
        if not (0 <= x <= EVAL_LIMIT and 0 <= y <= EVAL_LIMIT):
            problems.append(f"({x}, {y}) outside 0..={EVAL_LIMIT}")
    return problems


def render(table, meta):
    lines = [BEGIN, f"/// Knots (MCTS score, referee score) in centipawns; {meta}.\n", "#[rustfmt::skip]\n",
             f"pub const REPORT_TABLE: [(i32, i32); {len(table)}] = [\n"]
    row = []
    for x, y in table:
        row.append(f"({x}, {y}),")
        if len(row) == 6:
            lines.append("    " + " ".join(row) + "\n")
            row = []
    if row:
        lines.append("    " + " ".join(row) + "\n")
    lines.append("];\n")
    lines.append(END)
    return "".join(lines)


def pool_adjacent(values, weights):
    """Non-decreasing least-squares fit (pool-adjacent violators)."""
    blocks = []
    for v, w in zip(values, weights):
        blocks.append([v * w, w, 1])
        while len(blocks) > 1 and blocks[-2][0] / blocks[-2][1] > blocks[-1][0] / blocks[-1][1]:
            s, w2, n = blocks.pop()
            blocks[-1][0] += s
            blocks[-1][1] += w2
            blocks[-1][2] += n
    out = []
    for s, w, n in blocks:
        out += [s / w] * n
    return out


def positions(sources, count, per_game):
    picked = []
    for source in sources:
        db = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        for game in db.execute("SELECT id FROM games ORDER BY id"):
            rows = db.execute("SELECT ply, fen FROM moves WHERE game_id = ? AND ply >= 12 AND ply % 6 = 0 ORDER BY ply",
                              (game["id"],)).fetchall()
            fens = [r["fen"] for r in rows if r["fen"]]
            fens.sort(key=lambda f: hashlib.sha256(f.encode()).hexdigest())
            picked += fens[:per_game]
        db.close()
    seen = set()
    unique = []
    for fen in sorted(picked, key=lambda f: hashlib.sha256(f.encode()).hexdigest()):
        key = " ".join(fen.split()[:4])
        if key not in seen:
            seen.add(key)
            unique.append(fen)
    return unique[:count]


def fit(args):
    sys.path.insert(0, os.path.join(ROOT, "league"))
    import chess
    from cec import profiles
    from cec.config import Config
    from cec.uci import UciEngine

    config = Config.load(args.config)
    fens = [f for f in positions(args.source, args.positions * 2, args.per_game)
            if not chess.Board(f).is_game_over()][:args.positions]
    mcts_cmd = [args.engine or config.engine_path]
    mcts = UciEngine(mcts_cmd, name="mcts", startup_timeout=20.0, command_timeout=120.0)
    referee = UciEngine([config.engine_path], name="referee", startup_timeout=20.0, command_timeout=120.0)
    samples = []
    try:
        mcts.start()
        mcts.set_option("Profile", profiles.canonical_json({"family": "mcts", "abilities": {"opening": 1}}))
        mcts.set_option("Seed", 1)
        mcts.set_option("BaseBudget", int(config.base_budget))
        if args.tune is not None:
            mcts.set_option("Tune", " ".join((args.tune + " mcts.report=0").split()))
        referee.start()
        referee.set_option("Profile", profiles.canonical_json(profiles.load_profile(config.referee_profile_path)))
        referee.set_option("BaseBudget", int(config.base_budget))
        notes = mcts.is_ready()
        if any(n.lower().startswith(("setoption", "unknown option")) for n in notes):
            raise SystemExit(f"engine refused the settings: {notes}")
        for i, fen in enumerate(fens):
            mcts.new_game()
            mcts.set_position(fen, [])
            m = mcts.go(f"nodes {args.nodes}", timeout=300)
            referee.new_game()
            referee.set_position(fen, [])
            r = referee.go(f"nodes {args.referee_nodes}", timeout=300)
            if m.score_kind == "cp" and r.score_kind == "cp":
                samples.append((m.score_value, r.score_value))
            if (i + 1) % 100 == 0:
                print(f"  {i + 1}/{len(fens)} positions", flush=True)
    finally:
        mcts.close()
        referee.close()
    folded = [(abs(m), r if m >= 0 else -r) for m, r in samples]
    knots_x, knots_y, weights = [], [], []
    for lo, hi in zip(BIN_EDGES, BIN_EDGES[1:]):
        inside = [(m, r) for m, r in folded if lo <= m < hi]
        if len(inside) < args.min_bin:
            continue
        knots_x.append(statistics.median(m for m, _ in inside))
        knots_y.append(statistics.median(r for _, r in inside))
        weights.append(len(inside))
    ys = pool_adjacent(knots_y, weights)
    table = [(0, 0)]
    for x, y in zip(knots_x, ys):
        x, y = round(x), round(max(y, 0))
        if x <= table[-1][0]:
            continue
        y = max(y, table[-1][1] + 1)
        table.append((min(x, EVAL_LIMIT), min(y, EVAL_LIMIT)))
    report = {
        "positions": len(fens),
        "samples": len(samples),
        "bins": [(round(x), round(y), w) for x, y, w in zip(knots_x, knots_y, weights)],
        "table": table,
    }
    if args.samples_out:
        with open(args.samples_out, "w", encoding="utf-8") as handle:
            json.dump({"samples": samples, "fit": report}, handle)
    print(json.dumps(report, indent=1))
    problems = check(table)
    if problems:
        raise SystemExit("bad table: " + "; ".join(problems))
    meta = f"{len(samples)} positions, MCTS at {args.nodes} nodes, referee at {args.referee_nodes} nodes"
    with open(SOURCE, "r", encoding="utf-8") as handle:
        text = handle.read()
    text = text[:text.index(BEGIN)] + render(table, meta) + text[text.index(END) + len(END):]
    with open(SOURCE, "w", encoding="utf-8") as handle:
        handle.write(text)
    print(f"table of {len(table)} knots written to {SOURCE}")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--fit", action="store_true")
    ap.add_argument("--source", action="append", help="league-runner database (repeatable)")
    ap.add_argument("--config", default=None)
    ap.add_argument("--engine", default=None, help="MCTS engine binary (default: the configured one)")
    ap.add_argument("--tune", default=None, help="Tune value (screening build; mcts.report=0 is added)")
    ap.add_argument("--positions", type=int, default=600)
    ap.add_argument("--per-game", type=int, default=4)
    ap.add_argument("--nodes", type=int, default=120_000, help="MCTS nodes (default 4 x B 30,000)")
    ap.add_argument("--referee-nodes", type=int, default=240_000, help="referee nodes (default 8 x B)")
    ap.add_argument("--min-bin", type=int, default=8)
    ap.add_argument("--samples-out", default=None, help="write the samples and the fit (JSON)")
    args = ap.parse_args()
    if args.fit:
        return fit(args)
    with open(SOURCE, "r", encoding="utf-8") as handle:
        problems = check(read_table(handle.read()))
    for p in problems:
        print(p)
    print("ok" if not problems else "table is not valid")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
