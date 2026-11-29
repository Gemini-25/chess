#!/usr/bin/env python3
"""Ability sensitivity table of one family (milestone 2: alpha-beta; milestone 3: --family X).

For each ability except diligence three matches are played with every other
ability at 10: level 20 against level 1, level 10 against level 1 and level
20 against level 10. A match starts with --games games (400). The 1-v-20
match is the one that is judged (40..250 Elo); following the spec's
measurement rule it is doubled while its 95% interval straddles one of the
two lines, up to --max-games (1,600) and up to two games per opening of the
set. A cell that still straddles a line at 1,600 games is judged on its
value; a cell that could not be extended that far because the opening set
is too small is reported as undecided.

    .venv/bin/python tools/m2_sensitivity.py --games 400 --jobs 3
    .venv/bin/python tools/m2_sensitivity.py --abilities calc,vision --games 400

    .venv/bin/python tools/m2_sensitivity.py --family human --games 400   (reports/m3-sensitivity-human.md)

Resumable: finished games are skipped, and an extended match keeps its
earlier games. Writes reports/m2-sensitivity.md (alpha-beta) or
reports/m3-sensitivity-<family>.md (data/m3/sensitivity.sqlite).
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "league"))

from cec import elo, measure, profiles  # noqa: E402
from cec.config import ConfigError  # noqa: E402

RUN = "sensitivity"
PAIRINGS = (("1v20", 20, 1), ("1v10", 10, 1), ("10v20", 20, 10))
ABILITY_KO = {
    "calc": "계산력",
    "vision": "시야",
    "focus": "집중력",
    "mental": "멘탈",
    "opening": "오프닝 지식",
    "endgame": "엔드게임 지식",
    "positional": "포지션 감각",
    "memory": "기억력",
}
PASS_MIN = 40.0
PASS_MAX = 250.0


def level_player(ctx, ability, level):
    profile = profiles.make_profile(
        f"{ability}-{level}", ctx.family_name(), 10, abilities={ability: level}
    )
    return measure.as_player(profile)


def match_name(ability, pairing):
    return f"sens/{ability}/{pairing}"


def main(argv=None):
    parser = measure.parser_for(__doc__.splitlines()[0], default_games=400)
    parser.add_argument("--abilities", default=",".join(profiles.MEASURED_ABILITIES))
    parser.add_argument("--max-games", type=int, default=measure.MAX_MATCH_GAMES, help="upper limit when a match is extended")
    parser.add_argument("--extend-all", action="store_true", help="apply the extension rule to all three matches")
    parser.add_argument(
        "--side-games",
        type=int,
        default=None,
        help="games of the 1-v-10 and 10-v-20 matches, which are reported but not judged (default: --games)",
    )
    parser.add_argument("--referee", default="on_demand", choices=("on_demand", "every_move"))
    args = parser.parse_args(argv)
    ctx = measure.Context(args, "sensitivity")
    abilities = [a.strip() for a in args.abilities.split(",") if a.strip()]
    for ability in abilities:
        if ability not in profiles.MEASURED_ABILITIES:
            raise ConfigError(f"unknown ability {ability!r}")
    side_games = args.side_games if args.side_games is not None else args.games
    if args.games % 2 or side_games % 2:
        raise ConfigError("--games and --side-games must be even (colour-swapped pairs)")
    lines_judged = (PASS_MIN, PASS_MAX)
    # One run per set of settings (see measure.Context.run_name).
    run = ctx.run_name(RUN, args.referee)

    planned = {}
    for ability in abilities:
        for pairing, _, _ in PAIRINGS:
            planned[(ability, pairing)] = args.games if pairing == "1v20" or args.extend_all else side_games

    def jobs_for(targets):
        jobs = []
        for (ability, pairing), games in sorted(targets.items()):
            _, high, low = next(p for p in PAIRINGS if p[0] == pairing)
            jobs += measure.pair_jobs(
                match_name(ability, pairing),
                level_player(ctx, ability, high),
                level_player(ctx, ability, low),
                games,
                ctx.openings,
                ctx.run_seed,
                base_budget=ctx.base_budget,
                referee_mode=args.referee,
            )
        return jobs

    def read_stats():
        with ctx.store() as store:
            run_id = store.get_run(run)["id"]
            out = {}
            for key in planned:
                games = measure.match_games(store, run_id, match_name(*key))
                # Only the planned games count (a database may hold more
                # from an earlier, longer run).
                games = [g for g in games if g["meta"]["pair"] < planned[key] // 2]
                out[key] = (elo.match_stats(measure.match_clusters(games)), games)
            return out, measure.error_summary(store, run_id)

    while True:
        ctx.run(jobs_for(planned), run)
        stats, errors = read_stats()
        extended = False
        for key, (s, _) in stats.items():
            ability, pairing = key
            if pairing != "1v20" and not args.extend_all:
                continue
            if s["games"] < planned[key]:
                # Unfinished games (failed jobs): nothing to judge yet.
                continue
            more = measure.extended_games(
                planned[key], s["elo_lo"], s["elo_hi"], lines_judged, ctx.openings, args.max_games
            )
            if more is not None:
                planned[key] = more
                extended = True
        if not extended:
            break

    all_games = [g for _, games in stats.values() for g in games]
    lines = measure.header_lines(
        measure.tool_title(ctx, "마일스톤 2 알파베타 능력치 민감도 표", "능력치 민감도 표"),
        ctx,
        len(all_games),
        extra=[
            ("가문", ctx.family_name()),
            ("심판 방식", args.referee),
            (
                "칸마다 판 수",
                f"1 대 20은 {args.games}판, 1 대 10과 10 대 20은 {side_games}판에서 시작. 1 대 20의 95% 구간이 40이나 250에 걸치면 두 배씩 최대 {args.max_games:,}판 "
                f"(오프닝 {len(ctx.openings)}개로는 한 대진에 최대 {measure.max_match_games(ctx.openings, args.max_games):,}판)",
            ),
        ],
    )
    verdicts = []
    rows = []
    for ability in abilities:
        s, _ = stats[(ability, "1v20")]
        cells = [ABILITY_KO.get(ability, ability)]
        for pairing, _, _ in PAIRINGS:
            st, _ = stats[(ability, pairing)]
            cells.append(f"{elo.format_elo(st)} ({st['games']}판)")
        straddling = measure.extension_verdict(
            planned[(ability, "1v20")], s["elo_lo"], s["elo_hi"], lines_judged, ctx.openings, args.max_games
        )
        short_of_openings = bool(straddling) and planned[(ability, "1v20")] < args.max_games
        if s["elo"] is None:
            verdict = "측정 없음"
        elif short_of_openings:
            # The spec's rule could not be carried out: no verdict.
            verdict = f"판정 보류 ({straddling})"
        elif s["elo"] < PASS_MIN:
            verdict = "40 미만: 연결 재설계 필요"
        elif s["elo"] > PASS_MAX:
            verdict = "250 초과: 눈금 조정 필요"
        else:
            verdict = "통과"
        if straddling and not short_of_openings and s["elo"] is not None:
            verdict += f" ({straddling}, 그 값으로 판정)"
        verdicts.append(verdict)
        cells.append(verdict)
        rows.append(cells)
    passed = sum(1 for v in verdicts if v.startswith("통과"))
    lines += [
        "## 결론",
        "",
        f"- 능력치 {len(abilities)}개 중 {passed}개가 1 대 20에서 40~250 Elo 안에 들어왔습니다.",
        "- 값은 높은 단계 쪽에서 본 Elo 차이고, 대괄호는 95% 구간입니다(같은 오프닝에서 흑백을 바꾼 2판을 한 묶음으로 계산).",
        "- 계산력은 엔진 동작이 아니라 실행기가 주는 예산 배율(1이면 0.7배, 20이면 1.4배)로만 반영됩니다.",
        "",
        "## 민감도 표",
        "",
    ]
    lines += measure.markdown_table(["능력치", "1 대 20", "1 대 10", "10 대 20", "판정 (1 대 20)"], rows)
    lines += ["", "## 칸별 상세", ""]
    detail = []
    for ability in abilities:
        for pairing, high, low in PAIRINGS:
            st, _ = stats[(ability, pairing)]
            detail.append(
                (
                    ABILITY_KO.get(ability, ability),
                    f"{high} 대 {low}",
                    st["games"],
                    f"+{st['wins']} ={st['draws']} -{st['losses']}",
                    measure.fmt_pct(st["score"]),
                    measure.fmt_pct(st["draw_rate"]),
                    elo.format_elo(st),
                )
            )
    lines += measure.markdown_table(
        ["능력치", "대진 (높은 쪽 대 낮은 쪽)", "판 수", "승무패", "득점률", "무승부율", "Elo 차 [95% 구간]"], detail
    )
    lines += [
        "",
        "## 엔진 오류",
        "",
        f"- 불법수 {errors['illegal_move']}건, 크래시 {errors['crash']}건, 응답 없음 {errors['no_response']}건, "
        f"예산 부족패 {errors['budget']}건, 끝내지 못한 판 {errors['failed_jobs']}건",
        "",
    ]
    lines += measure.cost_lines(all_games)
    measure.write_report(ctx.report_path, lines)
    for ability, verdict in zip(abilities, verdicts):
        s, _ = stats[(ability, "1v20")]
        print(f"{ability:<11} 1v20 {elo.format_elo(s):<22} {s['games']:>5} games  {verdict}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
