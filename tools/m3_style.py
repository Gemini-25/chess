#!/usr/bin/env python3
"""Milestone 3 personality checks (spec "성향 검증" and "성향 손실").

Statistics (default mode): for every family and personality axis a +2
player and a -2 player (that axis at +-2.00, everything else 0, abilities
10) each play the standard player of every league family, 80 games per
opponent (400 per player). Per game the statistic of the spec's table is
taken for the measured player (see cec/stylestats.py for the exact
readings); the +2 player must differ from the -2 player in the expected
direction with p < 0.01 (one-sided Welch t for means, two-proportion z for
the draw rate, normal approximation). 27 of the 30 combinations must pass.
Only the aggression games use the referee on every move (sacrifices are
commentary events); the others call it on demand.

Loss (--loss): every family's personality-loss players play the neutral
standard player of their family, 400 games each. Default set (--loss-set
both, the spec's fourteen since 2026-11-30): the twelve one-axis +2 and -2
players and the all-axes +2 and -2 players; --loss-set single leaves out the
six one-axis -2 players (eight).
Each must lose at most 50 Elo. Following the measurement rule a match is
doubled while its 95% interval straddles -50, up to 1,600 games.

    .venv/bin/python tools/m3_style.py --jobs 3
    .venv/bin/python tools/m3_style.py --loss --jobs 3
    .venv/bin/python tools/m3_style.py --families alphabeta --opponents alphabeta,baseline --axes trade,contempt \\
        --games 2 --base-budget 300 --jobs 1 --allow-stale-openings

Resumable. Writes reports/m3-style.md (reports/m3-style-loss.md with --loss).
"""

import json
import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "league"))

from cec import elo, families, measure, profiles, stylestats  # noqa: E402
from cec.config import ConfigError  # noqa: E402

RUN = "style"
RUN_LOSS = "style-loss"
ALPHA = 0.01
REQUIRED_SHARE = 27 / 30
LOSS_LIMIT = -50.0
SIGNS = ((1, "+2"), (-1, "-2"))


def personality_player(family, axis_values, label):
    profile = profiles.personality_player(f"{family}-{label}", family, axis_values)
    return measure.as_player(profile)


# Spec "성향 손실" (2026-11-30): fourteen players, the one-axis +2 and -2
# players and the all-axes +2 and -2 players.
DEFAULT_LOSS_SET = "both"


def loss_players(family, which):
    """[(label, personality)] of the loss set."""
    out = [(f"{axis}+2", {axis: 200}) for axis in profiles.PERSONALITY]
    if which == "both":
        out += [(f"{axis}-2", {axis: -200}) for axis in profiles.PERSONALITY]
    out.append(("all+2", {axis: 200 for axis in profiles.PERSONALITY}))
    out.append(("all-2", {axis: -200 for axis in profiles.PERSONALITY}))
    return out


def style_match(family, axis, sign_label, opponent):
    return f"style/{family}/{axis}{sign_label}/vs-{opponent}"


def run_statistics(ctx, args, names, opponents, axes):
    run = ctx.run_name(RUN, ",".join(names), ",".join(opponents), ",".join(axes))
    jobs = []
    plan = []
    for family in names:
        for axis in axes:
            mode = "every_move" if axis in stylestats.EVERY_MOVE_AXES else "on_demand"
            for sign, sign_label in SIGNS:
                me = personality_player(family, {axis: 200 * sign}, f"{axis}{sign_label}")
                for opponent in opponents:
                    match = style_match(family, axis, sign_label, opponent)
                    plan.append((family, axis, sign, match))
                    jobs += measure.pair_jobs(
                        match,
                        me,
                        measure.as_player(ctx.family_profile(opponent, "standard")),
                        args.games,
                        ctx.openings,
                        ctx.run_seed,
                        base_budget=ctx.base_budget,
                        referee_mode=mode,
                    )
    ctx.run(jobs, run)
    values = {}
    keys = {}
    all_games = []
    with ctx.store() as store:
        run_id = store.get_run(run)["id"]
        for family, axis, sign, match in plan:
            _, rows = measure.planned_stats(store, run_id, match, args.games)
            all_games += rows
            statistic = stylestats.AXIS_STATISTIC[axis][0]
            bucket = values.setdefault((family, axis, sign), [])
            pair_keys = keys.setdefault((family, axis, sign), [])
            for game in rows:
                side = game["meta"].get("a", "w")
                events = store.events(game_id=game["id"])
                moves = store.moves(game["id"])
                budgets = json.loads(game["budgets_json"])
                bucket.append(stylestats.game_statistics(game, moves, events, side, budgets)[statistic])
                pair_keys.append((match, game["meta"].get("pair")))
        errors = measure.error_summary(store, run_id)

    combos = []
    for family in names:
        for axis in axes:
            test = stylestats.axis_test(
                axis,
                values.get((family, axis, 1), []),
                values.get((family, axis, -1), []),
                keys.get((family, axis, 1), []),
                keys.get((family, axis, -1), []),
            )
            passed = test["p"] is not None and test["p"] < args.alpha
            combos.append((family, axis, test, passed))
    passed = sum(1 for c in combos if c[3])
    required = math.ceil(REQUIRED_SHARE * len(combos) - 1e-9)
    ok = passed >= required

    lines = measure.header_lines(
        "마일스톤 3 성향 검증 리포트",
        ctx,
        len(all_games),
        extra=[
            ("측정한 가문", ", ".join(families.family_ko(n) for n in names)),
            ("상대", ", ".join(f"{o} 표준 선수" for o in opponents)),
            ("대진", f"가문과 축마다 +2 선수와 −2 선수가 상대마다 {args.games}판 (선수마다 {args.games * len(opponents):,}판)"),
            ("심판", "공격성 칸만 매 수 심판(희생 이벤트), 나머지는 필요할 때만"),
            ("판정", f"한쪽 검정 p < {args.alpha:g}. 단위는 색을 바꾼 두 판(같은 오프닝)의 평균이고, 무승부율도 같은 웰치 t(정규 근사)입니다"),
        ],
    )
    lines += [
        "## 결론",
        "",
        f"- 조합 {len(combos)}개 가운데 **{passed}개**가 기대한 방향으로 p < {args.alpha:g}입니다. 기준 {required}개 이상: {'통과' if ok else '미달'}."
        + ("" if len(combos) == 30 else f" (명세의 30개 조합 가운데 {len(combos)}개만 잰 실행입니다.)"),
        "- 값은 측정 선수 쪽에서 본 판당 평균이고, 차는 +2 선수 − −2 선수의 쌍 평균 차와 그 95% 구간입니다. 통계를 낼 수 없는 판(짧아서 30수·40수에 닿지 않은 판)은 그 통계에서 뺐습니다.",
        "- 한 쌍의 두 판은 오프닝이 같아 독립이 아니므로(쓴 예산 비율의 쌍 안 상관 약 +0.46), 검정의 단위를 쌍으로 했습니다.",
        "",
        "## 통계의 정의",
        "",
    ]
    lines += measure.markdown_table(
        ["축", "통계", "+2 쪽이"],
        [
            (stylestats.AXIS_KO[a], stylestats.STATISTIC_KO[stylestats.AXIS_STATISTIC[a][0]], "많다" if stylestats.AXIS_STATISTIC[a][1] > 0 else "적다")
            for a in axes
        ],
    )
    lines += [
        "",
        "- 기물 합이 뒤진 수: 자기 수를 둔 뒤 자기 기물 합(P=1, N=B=3, R=5, Q=9)이 상대보다 작은 수.",
        "- 남은 폰: 오프닝 수순을 포함해 60번째 수(백·흑 각 30번)를 둔 뒤 판 위의 폰 수(양쪽 합).",
        "- 교환: 나이트·비숍·룩·퀸을 잡은 수에 상대가 바로 같은 칸에서 같은 값의 기물로 되잡은 것(나이트와 비숍은 같은 값). 양쪽의 교환을 모두 셉니다.",
        "- 쓴 예산 비율: 오프닝 수순을 포함해 80번째 수까지 자기 수에 쓴 노드 ÷ 그때까지 받은 예산(기본분 + 자기 수마다 추가분).",
        "",
        "## 조합별 결과",
        "",
    ]
    rows = []
    for family, axis, test, good in combos:
        rows.append(
            (
                family,
                stylestats.AXIS_KO[axis],
                "-" if test["plus"] is None else f"{test['plus']:.3f} ({test['n_plus']})",
                "-" if test["minus"] is None else f"{test['minus']:.3f} ({test['n_minus']})",
                "-" if test["diff"] is None else (
                    f"{test['diff']:+.3f}"
                    + ("" if test["ci"][0] is None else f" [{test['ci'][0]:+.3f}, {test['ci'][1]:+.3f}]")
                ),
                "-" if test["p"] is None else f"{test['p']:.2g}",
                "통과" if good else "미달",
            )
        )
    lines += measure.markdown_table(["가문", "축", "+2 선수 (판 수)", "−2 선수 (판 수)", "차 [95% 구간]", "p (기대 방향)", "판정"], rows)
    lines += [
        "",
        "## 엔진 오류",
        "",
        f"- 불법수 {errors['illegal_move']}건, 크래시 {errors['crash']}건, 응답 없음 {errors['no_response']}건, "
        f"예산 부족패 {errors['budget']}건, 내부 오류 {errors['internal_error']}건, 끝내지 못한 판 {errors['failed_jobs']}건",
        "",
    ]
    lines += measure.cost_lines(all_games)
    measure.write_report(ctx.report_path, lines)
    print(f"style: {passed}/{len(combos)} combinations pass (need {required}) -> {'PASS' if ok else 'FAIL'}")
    return 0 if ok else 1


def run_loss(ctx, args, names):
    run = ctx.run_name(RUN_LOSS, ",".join(names), args.loss_set)
    planned = {}
    spec = {}
    for family in names:
        neutral = measure.as_player(ctx.family_profile(family, "standard"))
        for label, values in loss_players(family, args.loss_set):
            match = f"loss/{family}/{label}"
            planned[match] = args.games
            spec[match] = (family, label, personality_player(family, values, label), neutral)

    def jobs_for():
        jobs = []
        for match, (family, label, me, neutral) in sorted(spec.items()):
            jobs += measure.pair_jobs(match, me, neutral, planned[match], ctx.openings, ctx.run_seed,
                                      base_budget=ctx.base_budget, referee_mode="on_demand")
        return jobs

    while True:
        ctx.run(jobs_for(), run)
        stats = {}
        all_games = []
        with ctx.store() as store:
            run_id = store.get_run(run)["id"]
            for match in spec:
                s, rows = measure.planned_stats(store, run_id, match, planned[match])
                stats[match] = s
                all_games += rows
            errors = measure.error_summary(store, run_id)
        grown = False
        for match, s in stats.items():
            if s["games"] < planned[match]:
                continue
            more = measure.extended_games(planned[match], s["elo_lo"], s["elo_hi"], (LOSS_LIMIT,), ctx.openings, args.max_games)
            if more is not None:
                planned[match] = more
                grown = True
        if not grown:
            break

    rows = []
    verdicts = []
    for match in sorted(spec):
        family, label, _, _ = spec[match]
        s = stats[match]
        note = measure.extension_verdict(planned[match], s["elo_lo"], s["elo_hi"], (LOSS_LIMIT,), ctx.openings, args.max_games)
        undecided = bool(note) and planned[match] < args.max_games
        ok = s["elo"] is not None and s["elo"] >= LOSS_LIMIT and not undecided
        verdicts.append(ok)
        word = "측정 없음" if s["elo"] is None else (f"판정 보류 ({note})" if undecided else ("통과" if ok else "50 Elo 넘게 잃음") + (f" ({note}, 그 값으로 판정)" if note else ""))
        rows.append((family, label, s["games"], f"+{s['wins']} ={s['draws']} -{s['losses']}", measure.fmt_pct(s["score"]), elo.format_elo(s), word))
    passed = sum(1 for v in verdicts if v)
    lines = measure.header_lines(
        "마일스톤 3 성향 손실 리포트",
        ctx,
        len(all_games),
        extra=[
            ("측정한 가문", ", ".join(families.family_ko(n) for n in names)),
            ("선수 구성", "축 하나만 +2인 6명과 여섯 축 모두 +2, 모두 −2인 2명 (8명, 명세의 14명이 아님)"
             if args.loss_set == "single"
             else "축 하나만 +2 또는 −2인 12명과 여섯 축 모두 +2, 모두 −2인 2명 (14명)"),
            ("대진", f"같은 가문의 성향 0 표준 선수와 {args.games}판에서 시작, 95% 구간이 −50에 걸치면 두 배씩 최대 "
             f"{measure.max_match_games(ctx.openings, args.max_games):,}판"),
        ],
    )
    lines += [
        "## 결론",
        "",
        f"- {len(verdicts)}명 가운데 {passed}명이 성향 0 선수에게 50 Elo 이하로 잃었습니다. 기준: 모두. {'통과' if passed == len(verdicts) else '미달'}.",
        "- 값은 성향 선수 쪽에서 본 Elo 차와 95% 구간입니다(음수가 잃은 것).",
        "- 선수 구성의 기본값은 명세의 14명입니다(2026-11-30 사용자 결정 12, `reports/m3-decisions.md`). "
        "`--loss-set single`은 축 하나만 −2인 6명을 뺀 8명이라 명세 항목을 판정하지 못합니다.",
        "",
        "## 선수별 결과",
        "",
    ]
    lines += measure.markdown_table(["가문", "선수", "판 수", "승무패", "득점률", "Elo 차 [95% 구간]", "판정"], rows)
    lines += [
        "",
        "## 엔진 오류",
        "",
        f"- 불법수 {errors['illegal_move']}건, 크래시 {errors['crash']}건, 응답 없음 {errors['no_response']}건, "
        f"예산 부족패 {errors['budget']}건, 내부 오류 {errors['internal_error']}건, 끝내지 못한 판 {errors['failed_jobs']}건",
        "",
    ]
    lines += measure.cost_lines(all_games)
    measure.write_report(ctx.report_path, lines)
    print(f"style loss: {passed}/{len(verdicts)} players within 50 Elo -> {'PASS' if passed == len(verdicts) else 'FAIL'}")
    return 0 if passed == len(verdicts) else 1


def main(argv=None):
    parser = measure.parser_for(__doc__.splitlines()[0], default_games=None)
    measure.add_families_argument(parser)
    parser.add_argument("--opponents", default="league", help="families whose standard players are the opponents")
    parser.add_argument("--axes", default=",".join(stylestats.AXES))
    parser.add_argument("--alpha", type=float, default=ALPHA)
    parser.add_argument("--loss", action="store_true", help="personality loss instead of the statistics")
    parser.add_argument("--loss-set", default=DEFAULT_LOSS_SET, choices=("single", "both"),
                        help="loss players: both = the spec's 14 (default), single = 8 without the one-axis -2 players")
    parser.add_argument("--max-games", type=int, default=measure.MAX_MATCH_GAMES)
    args = parser.parse_args(argv)
    if args.family:
        raise ConfigError("m3_style.py takes --families, not --family")
    if args.games is None:
        args.games = 400 if args.loss else 80
    if args.games % 2:
        raise ConfigError("--games must be even (colour-swapped pairs)")
    ctx = measure.Context(args, "style-loss" if args.loss else "style", milestone="m3")
    names = families.parse_families(args.families, ctx.config)
    if args.loss:
        return run_loss(ctx, args, names)
    opponents = families.parse_families(args.opponents, ctx.config)
    axes = [a.strip() for a in args.axes.split(",") if a.strip()]
    for axis in axes:
        if axis not in stylestats.AXES:
            raise ConfigError(f"unknown axis {axis!r}")
    return run_statistics(ctx, args, names, opponents, axes)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
