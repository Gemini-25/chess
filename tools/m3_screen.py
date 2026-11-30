#!/usr/bin/env python3
"""Milestone 3 screening matches (reports/m3-decisions.md 4 and 14, step 2).

Not a formal measurement: small matches that choose among settings of a
family before the build is fixed. The standard player of family X at
budget multiplier m plays the standard alpha-beta player at 1x through the
league runner (league/cec): the league's node clock at its B (30,000 in
config/league.toml), league adjudication and the on-demand referee
(--referee every_move for the every-move referee; both give the same
results, spec "심판 엔진"), colour-swapped pairs on distinct openings. All
exchange rates are 1.0 while screening: the multiplier is the player's own,
and the referee gets the nodes of a league game (the rate left out), as in
tools/m3_rates.py.

Settings ("variants") are knob settings of a screening build (cargo
feature `tuning`; the knobs are listed by `--list-knobs`, see
engine/src/tuning.rs). Family X runs on that build with the UCI option
`Tune`; the alpha-beta player and the referee run on the configured
release binary. The screening binary is copied to
engine/target/screen-bin/<sha>/ and its digest is part of the run name, so
rebuilding it starts a new run instead of mixing builds. Every variant of a
run plays the same openings with the same seeds (game k of every variant),
so variants are compared pair by pair: "기준과의 차" is the mean
difference of the pair scores against the first variant with its 95%
interval.

    cd engine && cargo build --release -j 2 --features tuning --target-dir target/tuning
    .venv/bin/python tools/m3_screen.py --check-build --families human,knowledge,mcts,planner
    .venv/bin/python tools/m3_screen.py --family mcts --mult 4 --jobs 2 \\
        --variant base= --variant mix30=mcts.mix=300 --variant "cpuct2=mcts.cpuct=2000000"
    .venv/bin/python tools/m3_screen.py --family mcts --mult 4 --games 80 --variant mix30=mcts.mix=300

A variant is NAME=SPEC: NAME of letters, digits, '.', '_' or '-', SPEC the
value of `Tune` (knob settings separated by spaces; empty: the league
values). Running again with more --games or more variants extends the run.
The table goes to standard output and, with --report, to that file
(Korean Markdown). The database defaults to data/m3/screen.sqlite.
"""

import os
import re
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "league"))
sys.path.insert(0, os.path.join(ROOT, "tools"))

from cec import elo, families, measure, profiles  # noqa: E402
from cec.build import file_sha256  # noqa: E402
from cec.config import ConfigError  # noqa: E402
from cec.seeds import derive_seed  # noqa: E402
from cec.uci import UciEngine  # noqa: E402

import m3_rates  # noqa: E402

RUN = "screen"
ANCHOR_FAMILY = "alphabeta"
DEFAULT_TUNING = os.path.join(ROOT, "engine", "target", "tuning", "release", "cec-engine")
PIN_DIR = os.path.join(ROOT, "engine", "target", "screen-bin")
NAME = re.compile(r"^[A-Za-z0-9._-]{1,40}$")
FAMILY_KO = {"human": "인간형", "knowledge": "지식형", "mcts": "MCTS", "planner": "계획형", "alphabeta": "알파베타"}
# Lines of the MCTS adoption rule (decision 4): 40% at 4x passes, 45% is
# the aim; 36% is about -100 Elo.
SCORE_LINES = (0.36, 0.40, 0.45)
# --check-build: endings and a middlegame (decisions memo, appendix) ...
CHECK_FENS = (
    "8/8/4k3/6K1/8/6R1/8/8 w - - 0 1",
    "8/8/2k5/5K2/8/4Q3/8/8 w - - 0 1",
    "8/5k2/3p2p1/2pP3p/2P2P1P/6K1/8/8 w - - 0 40",
    "r2q1rk1/pp2bppp/2n1bn2/3p4/3P4/2NBBN2/PP3PPP/R2Q1RK1 w - - 4 11",
)
# ... and three opening lines from the start position (18-20 plies).
CHECK_LINES = (
    "e2e4 e7e5 g1f3 b8c6 f1c4 g8f6 d2d3 f8c5 c2c3 d7d6 e1g1 e8g8 b1d2 a7a6 a2a4 c8e6 c4e6 f7e6",
    "d2d4 d7d5 c2c4 e7e6 b1c3 g8f6 c1g5 f8e7 e2e3 e8g8 g1f3 b8d7 a1c1 c7c6 f1d3 d5c4 d3c4 f6d5",
    "e2e4 c7c5 g1f3 d7d6 d2d4 c5d4 f3d4 g8f6 b1c3 a7a6 c1e3 e7e5 d4b3 c8e6 f2f3 f8e7 d1d2 e8g8 e1c1 b8d7",
)


def parse_variants(items):
    variants = []
    for item in items or ["base="]:
        name, sep, spec = item.partition("=")
        if not sep or not NAME.match(name):
            raise ConfigError(f"--variant wants NAME=SPEC with a plain NAME, not {item!r}")
        if name in (v[0] for v in variants):
            raise ConfigError(f"variant {name!r} given twice")
        variants.append((name, " ".join(spec.split()) or "default"))
    return variants


def pin_binary(path):
    """A copy of the screening binary named by its digest (the run keeps
    using exactly this file even if the build is redone)."""
    if not os.path.isfile(path):
        raise ConfigError(
            f"screening binary {path} not found: cd engine && cargo build --release -j 2 --features tuning "
            "--target-dir target/tuning"
        )
    digest = file_sha256(path)
    folder = os.path.join(PIN_DIR, digest[:16])
    pinned = os.path.join(folder, os.path.basename(path))
    if not os.path.isfile(pinned) or file_sha256(pinned) != digest:
        os.makedirs(folder, exist_ok=True)
        shutil.copy2(path, pinned + ".tmp")
        os.replace(pinned + ".tmp", pinned)
    return pinned, digest


def check_tuning_binary(pinned, timeout=20.0):
    """Refuses a binary without the `Tune` option (a league build)."""
    engine = UciEngine([pinned], name="screen-check", startup_timeout=timeout, command_timeout=timeout)
    try:
        engine.start()
        if not engine.has_option("Tune"):
            raise ConfigError(f"{pinned} has no Tune option: build it with --features tuning")
    finally:
        engine.close()


def mult_text(permille):
    return f"{permille / 1000:g}"


def match_key(family, permille, variant):
    return f"{family}/x{mult_text(permille)}/{variant}"


def screen_jobs(ctx, family, permille, variants, games, pinned, referee_mode):
    """Jobs of every variant: game k of every variant has the same opening,
    colours and seed (paired comparison); no opening twice in a variant."""
    if games > 2 * len(ctx.openings):
        raise ConfigError(f"{games} games need {(games + 1) // 2} openings, the set has {len(ctx.openings)}")
    shared = f"screen/{family}"
    order = measure.opening_order(ctx.run_seed, shared, len(ctx.openings))
    anchor_profile = ctx.family_profile(ANCHOR_FAMILY, "standard")
    anchor = measure.as_player(anchor_profile, name=f"{ANCHOR_FAMILY}-x1")
    base_profile = ctx.family_profile(family, "standard")
    referee_nodes = m3_rates.referee_nodes(ctx.config, ctx.base_budget, base_profile, anchor_profile)
    jobs = []
    for name, spec in variants:
        key = match_key(family, permille, name)
        label = f"{family}-x{mult_text(permille)}-{name}"
        player = measure.as_player(
            profiles.with_name(base_profile, label),
            name=label,
            budget_mult_permille=None if permille == 1000 else permille,
            command=[pinned],
            options={"Tune": spec},
        )
        for game in range(games):
            pair = game // 2
            a_white = game % 2 == 0
            opening = ctx.openings[order[pair]]
            jobs.append(
                {
                    "job_id": f"{key}/{pair:05d}{'a' if a_white else 'b'}",
                    "white": player if a_white else anchor,
                    "black": anchor if a_white else player,
                    "opening": {"fen": opening["fen"], "id": opening.get("id")},
                    "seed": derive_seed(ctx.run_seed, shared, game),
                    "meta": {"match": key, "pair": pair, "a": "w" if a_white else "b", "variant": name},
                    "base_budget": ctx.base_budget,
                    "referee_mode": referee_mode,
                    "referee_nodes": referee_nodes,
                }
            )
    return jobs


def pair_means(rows):
    """{pair: mean score of player A over the pair's games}."""
    sums = {}
    for row in rows:
        meta = row["meta"]
        score = elo.score_of_result(row["result"], meta.get("a") == "w")
        sums.setdefault(meta["pair"], []).append(score)
    return {p: sum(v) / len(v) for p, v in sums.items() if len(v) == 2}


def paired_difference(rows, base_rows):
    """Mean difference of the pair scores (per game) against the base
    variant over the pairs both completed, with its 95% interval."""
    mine, base = pair_means(rows), pair_means(base_rows)
    common = sorted(set(mine) & set(base))
    if len(common) < 2:
        return None
    diffs = [mine[p] - base[p] for p in common]
    n = len(diffs)
    mean = sum(diffs) / n
    var = sum((d - mean) ** 2 for d in diffs) / (n - 1)
    half = 1.96 * (var / n) ** 0.5
    return mean, mean - half, mean + half, n


def summarise(rows, player_is_white):
    terminations = {}
    plies = nodes = moves = 0
    for row in rows:
        terminations[row["termination"]] = terminations.get(row["termination"], 0) + 1
        plies += row["plies"] or 0
        white = player_is_white(row)
        used = row["white_nodes"] if white else row["black_nodes"]
        nodes += used or 0
        moves += max(1, (row["plies"] or 0) // 2)
    return {
        "terminations": terminations,
        "avg_plies": plies / len(rows) if rows else 0.0,
        "nodes_per_move": nodes / moves if moves else 0.0,
    }


def pct(value):
    return "-" if value is None else f"{100 * min(1.0, max(0.0, value)):.1f}%"


def elo_text(s):
    if s["elo"] is None:
        return "-"
    lo = "-inf" if s["elo_lo"] is None else f"{s['elo_lo']:+.0f}"
    hi = "+inf" if s["elo_hi"] is None else f"{s['elo_hi']:+.0f}"
    return f"{s['elo']:+.0f} [{lo}, {hi}]"


def check_build(args):
    """The screening binary with no knob set plays exactly like the release
    binary: the same answers (move, score, depth, nodes, PV, info strings)
    to a game-like sequence of searches, for every family given."""
    from cec.config import Config

    config = Config.load(args.config)
    pinned, digest = pin_binary(args.tuning_engine)
    check_tuning_binary(pinned)
    from cec.openings import load_set

    start = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
    positions = [(o["fen"], []) for o in load_set(args.openings or config.openings_path)["openings"][:6]]
    positions += [(fen, []) for fen in CHECK_FENS]
    # Game lines past the opening book of an awakened player (8 own
    # moves), so that the pack runs.
    for line in CHECK_LINES:
        moves = line.split()
        positions += [(start, moves[:n]) for n in range(16, len(moves) + 1, 2)]
    names = families.parse_families(args.families, config)
    failures = 0
    for family in names:
        for pack in (0, 2):
            profile = {"family": family, "abilities": {"opening": 1}}
            if pack:
                profile["talent"] = {"stage": 2, "pack_level": pack}
            answers = []
            for path, tune in ((config.engine_path, None), (pinned, "default")):
                engine = UciEngine([path], name=f"check-{family}", startup_timeout=20.0, command_timeout=60.0)
                try:
                    engine.start()
                    engine.set_option("Profile", profiles.canonical_json(profile))
                    engine.set_option("Seed", 7)
                    engine.set_option("BaseBudget", int(config.base_budget))
                    if tune is not None:
                        engine.set_option("Tune", tune)
                    engine.new_game()
                    notes = engine.is_ready()
                    if any(n.lower().startswith(("setoption", "unknown option", "profile")) for n in notes):
                        raise ConfigError(f"{path}: {notes}")
                    out = []
                    for fen, moves in positions:
                        engine.set_position(fen, moves)
                        r = engine.go(f"nodes {args.check_nodes}", timeout=120)
                        out.append((r.bestmove, r.score_kind, r.score_value, r.depth, r.nodes, tuple(r.pv or []),
                                    tuple(sorted(r.strings.items()))))
                    answers.append(out)
                finally:
                    engine.close()
            same = answers[0] == answers[1]
            failures += not same
            print(f"  {family} pack {pack}: {'same' if same else 'DIFFERENT'} ({len(positions)} searches)", flush=True)
            if not same:
                for a, b, (fen, moves) in zip(answers[0], answers[1], positions):
                    if a != b:
                        print(f"    {fen} moves {' '.join(moves)}: release {a[:5]} / screening {b[:5]}")
                        break
    print(f"screening binary {digest[:16]} {'matches' if not failures else 'DIFFERS FROM'} the release binary")
    return 1 if failures else 0


def main(argv=None):
    parser = measure.parser_for(__doc__.splitlines()[0], default_games=40)
    parser.set_defaults(jobs=2)
    parser._option_string_actions["--family"].help = "family X of the screened player (required)"
    parser._option_string_actions["--jobs"].help = "concurrent games (default 2)"
    parser.add_argument("--mult", type=float, default=4.0, help="budget multiplier of X (default 4)")
    parser.add_argument("--variant", action="append", help="NAME=SPEC (repeatable; default: base=)")
    parser.add_argument("--referee", default="on_demand", choices=("on_demand", "every_move"))
    parser.add_argument("--tuning-engine", default=DEFAULT_TUNING, help="screening build (cargo feature tuning)")
    parser.add_argument("--check-build", action="store_true",
                        help="only compare the screening binary (no knob set) with the release binary")
    parser.add_argument("--families", default="human,knowledge,mcts,planner", help="--check-build: families")
    parser.add_argument("--check-nodes", type=int, default=20000, help="--check-build: go nodes per search")
    parser.add_argument("--list-knobs", action="store_true", help="print the knobs of the screening build")
    args = parser.parse_args(argv)
    if args.list_knobs:
        pinned, _ = pin_binary(args.tuning_engine)
        engine = UciEngine([pinned], name="knobs", startup_timeout=20.0, command_timeout=20.0)
        try:
            engine.start()
            engine.set_option("Tune", "help")
            for note in engine.is_ready():
                print(note)
        finally:
            engine.close()
        return 0
    if args.check_build:
        return check_build(args)
    if not args.family:
        raise ConfigError("--family is required: the screened family (human, knowledge, mcts or planner)")
    if args.games % 2:
        raise ConfigError("--games must be even (colour-swapped pairs)")
    if args.jobs > 2:
        print("warning: more than 2 games at once; this machine is shared (see the task notes)", file=sys.stderr)
    ctx = measure.Context(args, "screen", milestone="m3")
    # Every rate is 1.0 while screening: the multiplier is the player's own.
    ctx.config = ctx.config.with_overrides(
        {"budget": {"exchange_rate": {name: 1.0 for name in ctx.config.data["budget"].get("exchange_rate", {})}}}
    )
    # --family names the screened family X; the Context only uses it in
    # the run name and the default report name (the players' profiles come
    # from `family_profile`).
    family = ctx.family
    permille = int(round(args.mult * 1000))
    variants = parse_variants(args.variant)
    pinned, digest = pin_binary(args.tuning_engine)
    check_tuning_binary(pinned)
    run = ctx.run_name(RUN, family, permille, args.referee, digest)
    jobs = screen_jobs(ctx, family, permille, variants, args.games, pinned, args.referee)
    ctx.run(jobs, run)

    table = []
    with ctx.store() as store:
        run_id = store.get_run(run)["id"]
        base_rows = None
        for name, spec in variants:
            key = match_key(family, permille, name)
            stats, rows = measure.planned_stats(store, run_id, key, args.games)
            if base_rows is None:
                base_rows = rows
            info = summarise(rows, lambda row: row["meta"].get("a") == "w")
            diff = None if rows is base_rows else paired_difference(rows, base_rows)
            table.append((name, spec, stats, info, diff))
        errors = measure.error_summary(store, run_id)

    mult = f"{permille / 1000:g}배"
    lines = [
        f"# 선별 대국: {FAMILY_KO.get(family, family)} {mult} 대 알파베타 1배",
        "",
        f"- 리그 실행기, 노드 시계 B = {ctx.base_budget:,}, 리그 판정, 심판 "
        f"{'필요할 때만' if args.referee == 'on_demand' else '매 수'}, 환율은 모두 1.0, "
        f"변형마다 {args.games}판(색을 바꾼 쌍, 겹치지 않는 오프닝, 변형끼리 같은 오프닝과 시드).",
        f"- 선별 빌드 `{digest[:16]}`(`--features tuning`), 알파베타와 심판은 `{ctx.build['binary_sha256'][:12]}`. "
        f"실행 `{run}`.",
        "- 판정용 측정이 아닙니다. 대괄호는 95% 구간입니다(쌍 단위).",
        "",
        "| 변형 | 손잡이 | 판 | 승무패 | 득점률 [95%] | Elo [95%] | 기준과의 차 [95%] | 평균 수 | 수당 노드(약) | 끝난 방식 |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for name, spec, s, info, diff in table:
        score = "-" if s["score"] is None else f"{pct(s['score'])} [{pct(s['score_lo'])}, {pct(s['score_hi'])}]"
        d = "-" if diff is None else f"{100 * diff[0]:+.1f}%p [{100 * diff[1]:+.1f}, {100 * diff[2]:+.1f}]"
        ends = ", ".join(f"{k} {v}" for k, v in sorted(info["terminations"].items()))
        lines.append(
            f"| {name} | `{spec}` | {s['games']} | +{s['wins']} ={s['draws']} -{s['losses']} | {score} | "
            f"{elo_text(s)} | {d} | {info['avg_plies']:.0f} | {info['nodes_per_move']:,.0f} | {ends} |"
        )
    lines.append("")
    lines.append("득점률 구간과 결정 4의 선(36% 약 −100 Elo, 40% 채택 기준, 45% 목표):")
    lines.append("")
    for name, spec, s, info, diff in table:
        if s["score"] is None:
            continue
        where = []
        for line in SCORE_LINES:
            if measure.interval_straddles(s["score_lo"], s["score_hi"], line):
                where.append(f"{100 * line:.0f}% 걸침")
            elif s["score_lo"] > line:
                where.append(f"{100 * line:.0f}% 위")
            else:
                where.append(f"{100 * line:.0f}% 아래")
        lines.append(f"- {name}: {', '.join(where)}")
    bad = {k: v for k, v in errors.items() if v}
    if bad:
        lines.append(f"- 엔진 오류: {bad}")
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
