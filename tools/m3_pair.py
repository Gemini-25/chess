#!/usr/bin/env python3
"""Milestone 3 two-player matches inside one family (reports/m3-decisions.md,
decisions 9 and 10).

Not a formal measurement. Player A and player B are the family's standard
player (profiles/test/standard.json played as --family) with a profile
fragment merged in each (--a, --b: JSON merged key by key, for example
'{"abilities": {"memory": 1}}' or '{"talent": {"pack_level": 2}}'), each at
its own budget multiplier (--mult-a, --mult-b) and optionally on the
screening build with a `Tune` value (--tune-a, --tune-b). The games go
through the league runner as in tools/m3_screen.py: the league's node clock
at its B, league adjudication, the on-demand referee with the nodes of a
league game, all exchange rates 1.0, colour-swapped pairs on distinct
openings.

    .venv/bin/python tools/m3_pair.py --family mcts --mult-a 4 --mult-b 4 \\
        --a '{"abilities": {"memory": 1}}' --b '{"abilities": {"memory": 20}}' --games 80
    .venv/bin/python tools/m3_pair.py --family mcts --mult-a 4 --mult-b 4 \\
        --a '{"talent": {"pack_level": 2}}' --b '{}' --games 100

Resumable; more --games extends the run.
"""

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "league"))
sys.path.insert(0, os.path.join(ROOT, "tools"))

from cec import elo, measure, profiles  # noqa: E402
from cec.config import ConfigError  # noqa: E402
from cec.seeds import derive_seed  # noqa: E402

import m3_rates  # noqa: E402
import m3_screen  # noqa: E402

RUN = "pair"


def merged(base, fragment):
    out = json.loads(json.dumps(base))
    for key, value in fragment.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key].update(value)
        else:
            out[key] = value
    return out


def player(ctx, family, fragment, permille, tune, label, tuning_engine):
    profile = profiles.with_name(merged(ctx.family_profile(family, "standard"), fragment), label)
    problems = profiles.profile_problems(profile)
    if problems:
        raise ConfigError(f"profile {label}: {problems}")
    fields = {"budget_mult_permille": None if permille == 1000 else permille}
    if tune is not None:
        pinned, digest = m3_screen.pin_binary(tuning_engine)
        m3_screen.check_tuning_binary(pinned)
        fields.update(command=[pinned], options={"Tune": " ".join(tune.split()) or "default"})
    else:
        digest = None
    return profile, measure.as_player(profile, name=label, **fields), digest


def main(argv=None):
    parser = measure.parser_for(__doc__.splitlines()[0], default_games=80)
    parser.set_defaults(jobs=2)
    parser.add_argument("--a", default="{}", help="profile fragment of player A (JSON)")
    parser.add_argument("--b", default="{}", help="profile fragment of player B (JSON)")
    parser.add_argument("--mult-a", type=float, default=1.0)
    parser.add_argument("--mult-b", type=float, default=1.0)
    parser.add_argument("--tune-a", default=None, help="Tune value of A (screening build)")
    parser.add_argument("--tune-b", default=None, help="Tune value of B (screening build)")
    parser.add_argument("--name-a", default="A")
    parser.add_argument("--name-b", default="B")
    parser.add_argument("--tuning-engine", default=m3_screen.DEFAULT_TUNING, help="screening build")
    args = parser.parse_args(argv)
    if not args.family:
        raise ConfigError("--family is required")
    if args.games % 2:
        raise ConfigError("--games must be even (colour-swapped pairs)")
    ctx = measure.Context(args, "pair", milestone="m3")
    ctx.config = ctx.config.with_overrides(
        {"budget": {"exchange_rate": {name: 1.0 for name in ctx.config.data["budget"].get("exchange_rate", {})}}}
    )
    family = ctx.family
    pa, pb = int(round(args.mult_a * 1000)), int(round(args.mult_b * 1000))
    frag_a, frag_b = json.loads(args.a), json.loads(args.b)
    prof_a, a, dig_a = player(ctx, family, frag_a, pa, args.tune_a, f"{family}-{args.name_a}", args.tuning_engine)
    prof_b, b, dig_b = player(ctx, family, frag_b, pb, args.tune_b, f"{family}-{args.name_b}", args.tuning_engine)
    if prof_a == prof_b and pa == pb and args.tune_a == args.tune_b:
        raise ConfigError("A and B are the same player")
    run = ctx.run_name(RUN, family, pa, pb, profiles.canonical_json(frag_a), profiles.canonical_json(frag_b),
                       args.tune_a, args.tune_b, dig_a, dig_b)
    if args.games > 2 * len(ctx.openings):
        raise ConfigError(f"{args.games} games need {args.games // 2} openings")
    order = measure.opening_order(ctx.run_seed, "pair", len(ctx.openings))
    referee_nodes = m3_rates.referee_nodes(ctx.config, ctx.base_budget, prof_a, prof_b)
    jobs = []
    for game in range(args.games):
        pair = game // 2
        a_white = game % 2 == 0
        opening = ctx.openings[order[pair]]
        jobs.append(
            {
                "job_id": f"pair/{pair:05d}{'a' if a_white else 'b'}",
                "white": a if a_white else b,
                "black": b if a_white else a,
                "opening": {"fen": opening["fen"], "id": opening.get("id")},
                "seed": derive_seed(ctx.run_seed, "pair", game),
                "meta": {"match": "pair", "pair": pair, "a": "w" if a_white else "b"},
                "base_budget": ctx.base_budget,
                "referee_mode": "on_demand",
                "referee_nodes": referee_nodes,
            }
        )
    ctx.run(jobs, run)
    with ctx.store() as store:
        run_id = store.get_run(run)["id"]
        s, rows = measure.planned_stats(store, run_id, "pair", args.games)
        info = m3_screen.summarise(rows, lambda row: row["meta"].get("a") == "w")
    ends = ", ".join(f"{k} {v}" for k, v in sorted(info["terminations"].items()))
    score = "-" if s["score"] is None else (
        f"{m3_screen.pct(s['score'])} [{m3_screen.pct(s['score_lo'])}, {m3_screen.pct(s['score_hi'])}]")
    lines = [
        f"# {m3_screen.FAMILY_KO.get(family, family)} 두 선수 대국",
        "",
        f"- 리그 실행기, 노드 시계 B = {ctx.base_budget:,}, 리그 판정, 심판 필요할 때만, 환율은 모두 1.0, "
        f"{args.games}판(색을 바꾼 쌍, 겹치지 않는 오프닝). 실행 `{run}`.",
        f"- A `{args.name_a}`: 표준 선수 + `{profiles.canonical_json(frag_a)}`, {pa / 1000:g}배"
        + (f", 손잡이 `{args.tune_a}`" if args.tune_a is not None else ""),
        f"- B `{args.name_b}`: 표준 선수 + `{profiles.canonical_json(frag_b)}`, {pb / 1000:g}배"
        + (f", 손잡이 `{args.tune_b}`" if args.tune_b is not None else ""),
        "",
        "| 판 | A의 승무패 | A의 득점률 [95%] | A − B Elo [95%] | 평균 수 | 끝난 방식 |",
        "|---|---|---|---|---|---|",
        f"| {s['games']} | +{s['wins']} ={s['draws']} -{s['losses']} | {score} | {m3_screen.elo_text(s)} | "
        f"{info['avg_plies']:.0f} | {ends} |",
    ]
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
