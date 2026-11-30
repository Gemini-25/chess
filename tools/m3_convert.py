#!/usr/bin/env python3
"""Milestone 3 conversion test of won endings (reports/m3-decisions.md,
decision 8; docs/m3-families.md 7.16).

Not a formal measurement. The family's standard player (opening knowledge
1, so that no book move is played from an ending) plays the winning side
of fixed won endings against the standard alpha-beta defender (also
opening 1) through the league runner: the league's node clock at its B,
league adjudication and the on-demand referee, all exchange rates 1.0 and
the attacker at budget multiplier --mult (the defender at 1x), as in
tools/m3_screen.py. Two position sets:

* "KQK/KRK": the 20 won K+Q v K and K+R v K positions of the design's
  conversion test (docs/m3-families.md 7.16, 10 each, White to move). The
  rule of decision 8: every one is won (mate or resignation adjudication).
* "won": won endings of the set file (--set, default
  data/m3-convert-endings.json): positions of real games, referee score
  +2 to +5 pawns for the side to move. The rule: the attacker converts
  about as many as the standard alpha-beta attacker, which plays the same
  positions as the control (always, at 1x).

    .venv/bin/python tools/m3_convert.py --family mcts --mult 4 [--tune "mcts.mix=300"] \\
        --allow-stale-openings
    .venv/bin/python tools/m3_convert.py --make-set --source data/m3/screen.sqlite --count 40

`--tune SPEC` plays the attacker on the screening build (cargo feature
`tuning`) with that `Tune` value, as m3_screen.py does. `--make-set` picks
the set from the games of league-runner databases (one position per game:
of the first three positions from ply 30 on, six plies apart, with at
most one rook and one minor piece per side, or a queen alone, the first
that the referee scores +200..+500 for the side to move at 8 B nodes) and writes it
(the positions are fixed, so later runs play the same ones).
"""

import hashlib
import json
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "league"))
sys.path.insert(0, os.path.join(ROOT, "tools"))

from cec import measure, profiles  # noqa: E402
from cec.config import ConfigError  # noqa: E402
from cec.seeds import derive_seed  # noqa: E402
from cec.uci import UciEngine  # noqa: E402

import m3_rates  # noqa: E402
import m3_screen  # noqa: E402

RUN = "convert"
ANCHOR_FAMILY = "alphabeta"
DEFAULT_SET = os.path.join(ROOT, "data", "m3-convert-endings.json")
# The 20 won K+Q v K and K+R v K positions of the design's conversion test
# (docs/m3-families.md 7.16; reports/m3-mcts.md, appendix), White to move.
BARE_KING = (
    ("KQK", "8/8/2k5/5K2/8/4Q3/8/8 w - - 0 1"),
    ("KQK", "8/8/2k5/7K/8/4Q3/8/8 w - - 0 1"),
    ("KQK", "8/Q7/8/8/6K1/3k4/8/8 w - - 0 1"),
    ("KQK", "8/8/2k5/8/8/8/8/K5Q1 w - - 0 1"),
    ("KQK", "8/8/3k4/8/6Q1/8/8/K7 w - - 0 1"),
    ("KQK", "8/8/5k2/8/8/8/8/2Q4K w - - 0 1"),
    ("KQK", "8/8/5k2/8/4K3/8/8/4Q3 w - - 0 1"),
    ("KQK", "8/8/8/8/4k3/6Q1/8/K7 w - - 0 1"),
    ("KQK", "6Q1/8/6K1/8/8/4k3/8/8 w - - 0 1"),
    ("KQK", "8/8/8/5k2/Q7/7K/8/8 w - - 0 1"),
    ("KRK", "8/8/4k3/6K1/8/6R1/8/8 w - - 0 1"),
    ("KRK", "8/3K4/8/3k4/8/4R3/8/8 w - - 0 1"),
    ("KRK", "8/1K6/5k2/8/8/8/6R1/8 w - - 0 1"),
    ("KRK", "8/1R6/8/1K6/8/3k4/8/8 w - - 0 1"),
    ("KRK", "8/6R1/1K6/5k2/8/8/8/8 w - - 0 1"),
    ("KRK", "8/7R/8/1K1k4/8/8/8/8 w - - 0 1"),
    ("KRK", "8/6RK/8/3k4/8/8/8/8 w - - 0 1"),
    ("KRK", "8/3K4/5k2/8/8/7R/8/8 w - - 0 1"),
    ("KRK", "8/8/8/4R3/2k3K1/8/8/8 w - - 0 1"),
    ("KRK", "8/8/2k5/8/4K3/8/8/R7 w - - 0 1"),
)
SCORE_LO, SCORE_HI = 200, 500
MIN_PLY = 30
# --make-set: up to this many endgame positions of a game are tried, at
# least this many plies apart; the first one in the score range is taken.
TRIES_PER_GAME = 3
TRY_SPACING = 6


def bare_king_positions():
    return list(BARE_KING)


def load_set(path):
    with open(path, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    return [("won", p["fen"]) for p in data["positions"]]


def side_to_move(fen):
    return fen.split()[1]


def no_book(profile):
    """The profile with opening knowledge 1 (no book move from an ending)."""
    profile = json.loads(json.dumps(profile))
    profile.setdefault("abilities", {})["opening"] = 1
    return profile


def convert_jobs(ctx, family, permille, positions, tuned, base_budget):
    """One game per position and attacker: the attacker (family X at the
    multiplier, and the alpha-beta control at 1x) plays the side to move."""
    defender_profile = no_book(ctx.family_profile(ANCHOR_FAMILY, "standard"))
    defender = measure.as_player(profiles.with_name(defender_profile, "alphabeta-defender"), name="alphabeta-defender")
    attackers = []
    x_profile = no_book(ctx.family_profile(family, "standard"))
    label = f"{family}-x{m3_screen.mult_text(permille)}"
    fields = {"budget_mult_permille": None if permille == 1000 else permille}
    if tuned:
        pinned, spec = tuned
        fields.update(command=[pinned], options={"Tune": spec})
    attackers.append((label, measure.as_player(profiles.with_name(x_profile, label), name=label, **fields)))
    if family != ANCHOR_FAMILY or permille != 1000 or tuned:
        control = no_book(ctx.family_profile(ANCHOR_FAMILY, "standard"))
        attackers.append(("alphabeta-x1", measure.as_player(profiles.with_name(control, "alphabeta-x1"), name="alphabeta-x1")))
    referee_nodes = m3_rates.referee_nodes(ctx.config, base_budget, x_profile, defender_profile)
    jobs = []
    for name, attacker in attackers:
        for i, (kind, fen) in enumerate(positions):
            white = side_to_move(fen) == "w"
            jobs.append(
                {
                    "job_id": f"{name}/{kind}/{i:03d}",
                    "white": attacker if white else defender,
                    "black": defender if white else attacker,
                    "opening": {"fen": fen, "id": f"{kind}-{i:03d}"},
                    "seed": derive_seed(ctx.run_seed, f"convert/{kind}", i),
                    "meta": {"match": f"{name}/{kind}", "a": "w" if white else "b", "kind": kind, "index": i},
                    "base_budget": base_budget,
                    "referee_mode": "on_demand",
                    "referee_nodes": referee_nodes,
                }
            )
    return jobs


def tally(rows):
    out = {"games": 0, "wins": 0, "draws": 0, "losses": 0, "ends": {}, "win_plies": []}
    for row in rows:
        white = row["meta"].get("a") == "w"
        won = row["result"] == ("1-0" if white else "0-1")
        lost = row["result"] == ("0-1" if white else "1-0")
        out["games"] += 1
        out["wins"] += won
        out["losses"] += lost
        out["draws"] += not won and not lost
        out["ends"][row["termination"]] = out["ends"].get(row["termination"], 0) + 1
        if won:
            out["win_plies"].append(row["plies"] or 0)
    return out


def make_set(args):
    """Picks the won endings from league-runner databases (see the module
    documentation) and writes them to --set."""
    import chess
    from cec.config import Config

    config = Config.load(args.config)
    candidates = []
    seen = set()
    for source in args.source or []:
        db = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        games = db.execute("SELECT id FROM games WHERE termination != 'error' ORDER BY id").fetchall()
        for game in games:
            rows = db.execute(
                "SELECT ply, fen FROM moves WHERE game_id = ? AND ply >= ? ORDER BY ply", (game["id"], MIN_PLY)
            ).fetchall()
            tries = []
            for row in rows:
                fen = row["fen"]
                if not fen or (tries and row["ply"] < tries[-1][1] + TRY_SPACING):
                    continue
                board = chess.Board(fen)
                if board.is_game_over() or board.is_check() or not endgame_material(board):
                    continue
                key = " ".join(fen.split()[:4])
                if key in seen:
                    continue
                seen.add(key)
                tries.append((fen, row["ply"]))
                if len(tries) == TRIES_PER_GAME:
                    break
            if tries:
                digest = hashlib.sha256(tries[0][0].encode()).hexdigest()
                candidates.append((digest, source, game["id"], tries))
        db.close()
    candidates.sort()
    referee_profile = profiles.load_profile(config.referee_profile_path)
    nodes = args.referee_nodes or 8 * int(config.base_budget)
    engine = UciEngine([config.engine_path], name="referee", startup_timeout=20.0, command_timeout=120.0)
    picked = []
    try:
        engine.start()
        engine.set_option("Profile", profiles.canonical_json(referee_profile))
        engine.set_option("BaseBudget", int(config.base_budget))
        for _, source, game_id, tries in candidates:
            if len(picked) >= args.count:
                break
            for fen, ply in tries:
                engine.new_game()
                engine.set_position(fen, [])
                r = engine.go(f"nodes {nodes}", timeout=300)
                if r.score_kind != "cp" or not (SCORE_LO <= r.score_value <= SCORE_HI):
                    continue
                picked.append({"fen": fen, "referee_cp": r.score_value, "source": os.path.basename(source),
                               "game": game_id, "ply": ply})
                print(f"  {len(picked):3d} {fen}  {r.score_value:+d}", flush=True)
                break
    finally:
        engine.close()
    data = {
        "meta": {
            "note": "won endings for tools/m3_convert.py: referee +200..+500 for the side to move",
            "referee_nodes": nodes,
            "engine_binary": measure.engine_build_info(config.engine_path, config.root)["binary_sha256"],
            "candidates": len(candidates),
        },
        "positions": picked,
    }
    with open(args.set, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=1, ensure_ascii=False)
        handle.write("\n")
    print(f"{len(picked)} positions written to {args.set} (from {len(candidates)} candidates)")
    return 0 if len(picked) >= args.count else 1


def endgame_material(board):
    """At most one rook and one minor piece per side, or a queen alone
    (and pawns); something besides kings and pawns on the board."""
    import chess

    some = False
    for color in (chess.WHITE, chess.BLACK):
        q = len(board.pieces(chess.QUEEN, color))
        r = len(board.pieces(chess.ROOK, color))
        m = len(board.pieces(chess.KNIGHT, color)) + len(board.pieces(chess.BISHOP, color))
        some = some or q + r + m > 0
        if q > 1 or (q == 1 and r + m > 0) or r > 1 or m > 1:
            return False
    return some


def main(argv=None):
    parser = measure.parser_for(__doc__.splitlines()[0], default_games=0)
    parser.set_defaults(jobs=2)
    parser.add_argument("--mult", type=float, default=4.0, help="budget multiplier of the attacker (default 4)")
    parser.add_argument("--tune", default=None, help="Tune value: play the attacker on the screening build")
    parser.add_argument("--tuning-engine", default=m3_screen.DEFAULT_TUNING, help="screening build")
    parser.add_argument("--set", default=DEFAULT_SET, help="won endings (JSON)")
    parser.add_argument("--make-set", action="store_true", help="pick the won endings from --source databases")
    parser.add_argument("--source", action="append", help="--make-set: league-runner database (repeatable)")
    parser.add_argument("--count", type=int, default=40, help="--make-set: positions")
    parser.add_argument("--referee-nodes", type=int, default=None, help="--make-set: referee nodes (default 8 B)")
    args = parser.parse_args(argv)
    if args.make_set:
        return make_set(args)
    if not args.family:
        raise ConfigError("--family is required")
    ctx = measure.Context(args, "convert", milestone="m3")
    ctx.config = ctx.config.with_overrides(
        {"budget": {"exchange_rate": {name: 1.0 for name in ctx.config.data["budget"].get("exchange_rate", {})}}}
    )
    family = ctx.family
    permille = int(round(args.mult * 1000))
    tuned = None
    if args.tune is not None:
        pinned, digest = m3_screen.pin_binary(args.tuning_engine)
        m3_screen.check_tuning_binary(pinned)
        tuned = (pinned, " ".join(args.tune.split()) or "default")
    positions = bare_king_positions() + load_set(args.set)
    extra = [family, permille, tuned[1] if tuned else "-", digest if tuned else "-"]
    run = ctx.run_name(RUN, *extra)
    jobs = convert_jobs(ctx, family, permille, positions, tuned, ctx.base_budget)
    ctx.run(jobs, run)

    with ctx.store() as store:
        run_id = store.get_run(run)["id"]
        groups = {}
        for job in jobs:
            groups.setdefault(job["meta"]["match"], None)
        results = {}
        for match in groups:
            rows = measure.match_games(store, run_id, match)
            results[match] = tally(rows)
    lines = [
        f"# 이긴 종반 마무리: {m3_screen.FAMILY_KO.get(family, family)} {permille / 1000:g}배",
        "",
        f"- 리그 실행기, 노드 시계 B = {ctx.base_budget:,}, 리그 판정, 심판 필요할 때만, 환율은 모두 1.0. "
        "공격하는 쪽만 배율을 받고, 지키는 쪽은 표준 알파베타 1배입니다. 두 쪽 모두 오프닝 지식 1(오프닝 지식 수 없음)입니다.",
        f"- 공격하는 쪽 손잡이: `{tuned[1]}`(선별 빌드 `{digest[:16]}`)" if tuned else "- 공격하는 쪽: 리그 빌드",
        f"- 실행 `{run}`. 판정용 측정이 아닙니다.",
        "",
        "| 공격하는 쪽 | 포지션 | 판 | 이김 | 비김 | 짐 | 이긴 판 평균 수 | 끝난 방식 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for match, t in results.items():
        attacker, kind = match.split("/", 1)
        plies = t["win_plies"]
        avg = f"{sum(plies) / len(plies):.1f}" if plies else "-"
        ends = ", ".join(f"{k} {v}" for k, v in sorted(t["ends"].items()))
        lines.append(f"| {attacker} | {kind} | {t['games']} | {t['wins']} | {t['draws']} | {t['losses']} | {avg} | {ends} |")
    print("\n".join(lines))
    if args.report:
        measure.write_report(args.report, lines)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
