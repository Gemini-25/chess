#!/usr/bin/env python3
"""Milestone 2 calibration of the base budget B against Stockfish.

For every B of a ladder the standard player (all abilities 10) plays
Stockfish at UCI_Elo 1500/1700/1900/2100/2300 with a fixed number of nodes
per move. The maximum-likelihood rating against those five anchors is the
Stockfish-equivalent Elo of the standard player at that B; the report names
the B that comes closest to 1900.

    .venv/bin/python tools/m2_bcal.py --b-list 5000,10000,20000,40000 --games 200 --jobs 3

Stockfish's weakened play is random, so these games are not reproducible;
the run is still resumable (finished games are skipped). Writes
reports/m2-bcal.md.
"""

import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "league"))

from cec import elo, measure, stockfish  # noqa: E402
from cec.config import ConfigError  # noqa: E402

RUN = "bcal"
TARGET = 1900.0


def interpolate_budget(points, target):
    """Budget at which the fitted Elo crosses `target`, interpolating
    linearly in log2(B) between the two neighbouring ladder points."""
    points = sorted((b, e) for b, e in points if e is not None)
    for (b1, e1), (b2, e2) in zip(points, points[1:]):
        if (e1 - target) * (e2 - target) <= 0 and e1 != e2:
            x = math.log2(b1) + (target - e1) * (math.log2(b2) - math.log2(b1)) / (e2 - e1)
            return 2.0 ** x
    return None


def main(argv=None):
    parser = measure.parser_for(__doc__.splitlines()[0], default_games=200)
    parser.add_argument("--b-list", default="5000,10000,20000,40000", help="ladder of B values")
    parser.add_argument("--elos", default=None, help="Stockfish UCI_Elo ladder (default: configuration)")
    parser.add_argument("--sf-nodes", type=int, default=None, help="Stockfish nodes per move (default: configuration)")
    parser.add_argument("--player", default="standard", help="test profile that is measured")
    parser.add_argument("--target", type=float, default=TARGET, help="Stockfish-equivalent Elo aimed at")
    args = parser.parse_args(argv)
    ctx = measure.Context(args, "bcal")
    if not stockfish.stockfish_available(ctx.config):
        raise ConfigError(f"Stockfish not found at {ctx.config.stockfish_path}")
    version = stockfish.stockfish_version(ctx.config) or "?"
    budgets = [int(x) for x in args.b_list.split(",") if x.strip()]
    ladder = (
        [int(x) for x in args.elos.split(",") if x.strip()]
        if args.elos
        else [int(x) for x in ctx.config.stockfish.get("elo_ladder", [1500, 1700, 1900, 2100, 2300])]
    )
    sf_nodes = args.sf_nodes or int(ctx.config.stockfish.get("nodes_per_move", 200000))
    player = measure.as_player(ctx.profile(args.player))

    jobs = []
    for b in budgets:
        for rung in ladder:
            opponent = stockfish.stockfish_player(ctx.config, rung, nodes=sf_nodes)
            jobs += measure.pair_jobs(
                f"bcal/B{b}/sf{rung}",
                player,
                opponent,
                args.games,
                ctx.openings,
                ctx.run_seed,
                base_budget=b,
                referee_mode="on_demand",
            )
    # One run per set of settings (see measure.Context.run_name).
    run = ctx.run_name(RUN, args.player, sf_nodes, version)
    ctx.run(jobs, run)

    cells = {}
    fits = {}
    with ctx.store() as store:
        run_id = store.get_run(run)["id"]
        all_games = []
        for b in budgets:
            rows = []
            for rung in ladder:
                games = measure.match_games(store, run_id, f"bcal/B{b}/sf{rung}")
                all_games += games
                stats = elo.match_stats(measure.match_clusters(games))
                cells[(b, rung)] = stats
                if stats["games"]:
                    rows.append({"anchor": rung, "games": stats["games"], "points": stats["points"], "se": stats["se"]})
            fits[b] = elo.fit_against_anchors(rows)
        errors = measure.error_summary(store, run_id)

    measured = [(b, fits[b]["elo"]) for b in budgets if fits[b]["elo"] is not None]
    closest = min(measured, key=lambda item: abs(item[1] - args.target))[0] if measured else None
    crossing = interpolate_budget(measured, args.target)
    slopes = []
    ordered = sorted(measured)
    for (b1, e1), (b2, e2) in zip(ordered, ordered[1:]):
        slopes.append((b1, b2, (e2 - e1) / (math.log2(b2) - math.log2(b1))))

    lines = measure.header_lines(
        measure.tool_title(ctx, "마일스톤 2 기준 예산 B 1차 측정 리포트", "기준 예산 B 측정 리포트"),
        ctx,
        len(all_games),
        extra=[
            ("측정 선수", f"`{args.player}` (가문 {ctx.family_name()})"),
            ("B 사다리", ", ".join(f"{b:,}" for b in budgets)),
            ("스톡피시", f"{version}, UCI_Elo {', '.join(str(r) for r in ladder)}, 수당 고정 {sf_nodes:,} 노드"),
            ("단마다 판 수", f"{args.games}판 (흑백을 바꾼 2판씩)"),
        ],
        base_budget="아래 사다리의 값마다 따로 측정",
    )
    lines += ["## 결론", ""]
    if closest is None:
        lines += ["측정된 판이 없습니다.", ""]
    else:
        fit = fits[closest]
        lines.append(
            f"- 표준 선수의 스톡피시 환산값이 {args.target:.0f}에 가장 가까운 B는 **{closest:,}**입니다 "
            f"(환산 {fit['elo']:.0f}, 95% 구간 {fit['lo']:.0f}~{fit['hi']:.0f})."
        )
        if crossing is not None:
            lines.append(
                f"- 사다리 사이를 log2(B)로 직선 보간하면 환산 {args.target:.0f}이 되는 B는 약 {crossing:,.0f}입니다."
            )
        else:
            lines.append(f"- 사다리 안에서 환산값이 {args.target:.0f}을 지나지 않아 보간값은 없습니다. 사다리를 넓혀 다시 재야 합니다.")
        lines.append(
            "- 환산값은 참고치입니다. UCI_Elo는 120초+1초 대국에서만 보정된 값이고, 여기서는 수당 고정 노드로 두었습니다. "
            "스톡피시의 약한 수는 무작위라서 이 측정은 다시 돌려도 똑같이 나오지 않습니다."
        )
        lines.append("")
    lines += ["## B별 스톡피시 환산 Elo", ""]
    lines += measure.markdown_table(
        ["B", "판 수", "환산 Elo", "95% 구간", f"{args.target:.0f}과의 차"],
        [
            (
                f"{b:,}",
                fits[b]["games"],
                measure.fmt_num(fits[b]["elo"]),
                "-" if fits[b]["lo"] is None else f"{fits[b]['lo']:.0f} ~ {fits[b]['hi']:.0f}",
                "-" if fits[b]["elo"] is None else f"{fits[b]['elo'] - args.target:+.0f}",
            )
            for b in budgets
        ],
    )
    if slopes:
        lines += ["", "예산이 두 배가 될 때 오르는 Elo:", ""]
        lines += measure.markdown_table(
            ["구간", "두 배당 Elo"], [(f"{b1:,} → {b2:,}", f"{slope:+.0f}") for b1, b2, slope in slopes]
        )
    lines += ["", "## 단별 결과 (표준 선수 기준)", ""]
    rows = []
    for b in budgets:
        for rung in ladder:
            s = cells[(b, rung)]
            rows.append(
                (
                    f"{b:,}",
                    rung,
                    s["games"],
                    f"+{s['wins']} ={s['draws']} -{s['losses']}",
                    measure.fmt_pct(s["score"]),
                    elo.format_elo(s),
                )
            )
    lines += measure.markdown_table(["B", "UCI_Elo", "판 수", "승무패", "득점률", "Elo 차 [95% 구간]"], rows)
    lines += [
        "",
        "Elo 차의 구간은 같은 오프닝에서 흑백을 바꾼 2판을 한 묶음으로 보고 계산했습니다.",
        "",
        "## 엔진 오류",
        "",
        f"- 불법수 {errors['illegal_move']}건, 크래시 {errors['crash']}건, 응답 없음 {errors['no_response']}건, "
        f"예산 부족패 {errors['budget']}건, 끝내지 못한 판 {errors['failed_jobs']}건",
        "",
    ]
    lines += measure.cost_lines(all_games)
    measure.write_report(ctx.report_path, lines)
    for b in budgets:
        fit = fits[b]
        if fit["elo"] is not None:
            print(f"B={b}: Stockfish-equivalent {fit['elo']:.0f} [{fit['lo']:.0f}, {fit['hi']:.0f}] over {fit['games']} games")
    if closest is not None:
        print(f"closest to {args.target:.0f}: B={closest}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
