#!/usr/bin/env python3
"""Milestone 3 family balance (spec "가문 균형").

The standard player of every family (all abilities 10, personality 0, the
configured exchange rate) plays every other one: 400 games per pair, 4,000
games for five families. One maximum-likelihood rating fit gives an Elo
per family; the highest minus the lowest must be within 100 Elo. The same
is measured at budget 0.5x and 2x (all players' budgets times the factor)
and with the perfect players (all abilities 20), with a limit of 150 Elo.

Following the spec's measurement rule, all matches of a condition are
doubled while the 95% interval of the spread (highest minus lowest family)
straddles its limit, up to 1,600 games per pair and two games per opening.

    .venv/bin/python tools/m3_balance.py --games 400 --jobs 3
    .venv/bin/python tools/m3_balance.py --mult 0.5          (one condition)
    .venv/bin/python tools/m3_balance.py --level perfect
    .venv/bin/python tools/m3_balance.py --families alphabeta,baseline --games 2 --base-budget 300 --allow-stale-openings

Resumable. Writes reports/m3-balance.md.
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "league"))

from cec import elo, families, measure, rates  # noqa: E402
from cec.config import ConfigError  # noqa: E402

RUN = "balance"
# condition -> (test profile, budget multiplier permille, limit in Elo, Korean label)
CONDITIONS = {
    "1": ("standard", 1000, 100.0, "표준 선수, 예산 1배"),
    "0.5": ("standard", 500, 150.0, "표준 선수, 예산 0.5배"),
    "2": ("standard", 2000, 150.0, "표준 선수, 예산 2배"),
    "perfect": ("perfect", 1000, 150.0, "만점 선수, 예산 1배"),
}


def parse_conditions(args):
    if args.mult is not None:
        key = f"{args.mult:g}"
        if key not in CONDITIONS:
            raise ConfigError("--mult takes 0.5, 1 or 2")
        return [key]
    if args.level is not None:
        if args.level != "perfect":
            raise ConfigError("--level takes 'perfect'")
        return ["perfect"]
    keys = [k.strip() for k in args.conditions.split(",") if k.strip()]
    for key in keys:
        if key not in CONDITIONS:
            raise ConfigError(f"unknown condition {key!r} (1, 0.5, 2, perfect)")
    return keys


def player(ctx, family, condition):
    name, mult, _, _ = CONDITIONS[condition]
    profile = ctx.family_profile(family, name)
    label = profile["name"] if mult == 1000 else f"{profile['name']}-x{mult / 1000:g}"
    return measure.as_player(profile, name=label, budget_mult_permille=None if mult == 1000 else mult)


def match_name(condition, a, b):
    return f"bal/{condition}/{a}-{b}"


def spread(fit, names):
    """(highest, lowest, difference, se) of the family ratings of a fit."""
    present = [n for n in names if n in fit["ratings"]]
    if len(present) < 2:
        return None, None, None, None
    high = max(present, key=lambda n: (fit["ratings"][n], n))
    low = min(present, key=lambda n: (fit["ratings"][n], n))
    diff, se = elo.rating_difference(fit, high, low)
    return high, low, diff, se


def spread_interval(results, names, replicates, seed):
    """95% interval of the spread (highest minus lowest family rating) by a
    parametric bootstrap: every match drawn again, the ratings fitted, the
    highest and lowest family taken again in each replicate. The standard
    error of the one difference between the two families that came out
    highest and lowest ignores that they were chosen after the fact (the
    largest of several noisy differences is biased upward)."""
    def statistic(sample):
        ratings = rates.fit_newton(sample, names[0])
        values = [ratings[n] for n in names if n in ratings]
        return max(values) - min(values) if len(values) >= 2 else None

    return rates.interval_of(rates.bootstrap(results, statistic, replicates=replicates, seed=seed))


def main(argv=None):
    parser = measure.parser_for(__doc__.splitlines()[0], default_games=400)
    measure.add_families_argument(parser)
    parser.add_argument("--conditions", default="1,0.5,2,perfect", help="conditions: 1, 0.5, 2, perfect")
    parser.add_argument("--mult", type=float, default=None, help="only the condition with this budget factor")
    parser.add_argument("--level", default=None, help="'perfect': only the perfect players")
    parser.add_argument("--max-games", type=int, default=measure.MAX_MATCH_GAMES)
    parser.add_argument("--referee", default="on_demand", choices=("on_demand", "every_move"))
    parser.add_argument("--bootstrap", type=int, default=2000, help="bootstrap replicates of the spread interval")
    args = parser.parse_args(argv)
    if args.family:
        raise ConfigError("m3_balance.py takes --families, not --family")
    ctx = measure.Context(args, "balance", milestone="m3")
    names = families.parse_families(args.families, ctx.config)
    if len(names) < 2:
        raise ConfigError("--families needs at least two families")
    conditions = parse_conditions(args)
    if args.games % 2:
        raise ConfigError("--games must be even (colour-swapped pairs)")
    run = ctx.run_name(RUN, args.referee, ",".join(names))
    pairs = [(a, b) for i, a in enumerate(names) for b in names[i + 1 :]]
    planned = {c: args.games for c in conditions}

    def jobs_for():
        jobs = []
        for condition in conditions:
            for a, b in pairs:
                jobs += measure.pair_jobs(
                    match_name(condition, a, b),
                    player(ctx, a, condition),
                    player(ctx, b, condition),
                    planned[condition],
                    ctx.openings,
                    ctx.run_seed,
                    base_budget=ctx.base_budget,
                    referee_mode=args.referee,
                )
        return jobs

    def read():
        out = {}
        with ctx.store() as store:
            run_id = store.get_run(run)["id"]
            for condition in conditions:
                matches = []
                rows = []
                for a, b in pairs:
                    s, games = measure.planned_stats(store, run_id, match_name(condition, a, b), planned[condition])
                    matches.append((a, b, s))
                    rows += games
                fit, fitted = measure.fit_matches(matches, anchor=names[0])
                ci = spread_interval(fitted, names, args.bootstrap, args.seed + len(out))
                out[condition] = {"matches": matches, "fit": fit, "games": rows, "spread_ci": ci}
            errors = measure.error_summary(store, run_id)
        return out, errors

    while True:
        ctx.run(jobs_for(), run)
        results, errors = read()
        extended = False
        for condition in conditions:
            limit = CONDITIONS[condition][2]
            _, _, diff, _ = spread(results[condition]["fit"], names)
            if diff is None or any(s["games"] < planned[condition] for _, _, s in results[condition]["matches"]):
                continue
            low, high = results[condition]["spread_ci"]
            more = measure.extended_games(planned[condition], low, high, (limit,), ctx.openings, args.max_games)
            if more is not None:
                planned[condition] = more
                extended = True
        if not extended:
            break

    all_games = [g for c in conditions for g in results[c]["games"]]
    lines = measure.header_lines(
        "마일스톤 3 가문 균형 리포트",
        ctx,
        len(all_games),
        extra=[
            ("가문", ", ".join(families.family_ko(n) for n in names)),
            ("심판 방식", args.referee),
            (
                "쌍마다 판 수",
                f"{args.games}판에서 시작. 가장 강한 가문과 가장 약한 가문의 차의 95% 구간이 기준에 걸치면 그 조건의 모든 대진을 "
                f"두 배씩 최대 {measure.max_match_games(ctx.openings, args.max_games):,}판",
            ),
        ],
    )
    lines += ["## 결론", ""]
    verdicts = []
    for condition in conditions:
        _, _, limit, label = CONDITIONS[condition]
        fit = results[condition]["fit"]
        high, low, diff, _ = spread(fit, names)
        if diff is None:
            lines.append(f"- {label}: 측정 없음.")
            verdicts.append(False)
            continue
        lo, hi = results[condition]["spread_ci"]
        note = measure.extension_verdict(planned[condition], lo, hi, (limit,), ctx.openings, args.max_games)
        undecided = bool(note) and planned[condition] < args.max_games
        ok = diff <= limit and not undecided
        verdicts.append(ok)
        word = f"판정 보류 ({note})" if undecided else (("통과" if ok else "기준 밖") + (f" ({note}, 그 값으로 판정)" if note else ""))
        interval = "" if lo is None else f" [{lo:.0f}, {hi:.0f}]"
        lines.append(
            f"- {label}: 가장 강한 {families.family_ko(high)}와 가장 약한 {families.family_ko(low)}의 차 "
            f"**{diff:.0f} Elo**{interval} (쌍마다 {planned[condition]:,}판). 기준 {limit:.0f} 이내: {word}."
        )
    lines += [
        "- 가문별 Elo는 그 조건의 모든 대진을 한꺼번에 맞춘 최대가능도 레이팅이고, 표의 값은 첫 가문과의 차와 95% 구간입니다.",
        f"- 차의 95% 구간은 모수 부트스트랩({args.bootstrap:,}번, 대진마다 결과를 다시 뽑고 레이팅을 다시 맞춘 뒤 가장 강한 가문과 "
        "가장 약한 가문을 다시 고름)입니다. 두 가문을 결과를 보고 고르므로 그 둘의 차 하나의 표준오차로는 구간이 좁게 나옵니다.",
        "",
    ]
    for condition in conditions:
        _, _, limit, label = CONDITIONS[condition]
        fit = results[condition]["fit"]
        lines += [f"## {label}", ""]
        rows = []
        for name in sorted(names, key=lambda n: -fit["ratings"].get(n, -1e9)):
            scores = [s for a, b, s in results[condition]["matches"] if name in (a, b) and s["games"]]
            points = sum(s["points"] if a == name else s["games"] - s["points"] for a, b, s in results[condition]["matches"] if name in (a, b) and s["games"])
            games = sum(s["games"] for s in scores)
            rows.append(
                (
                    families.family_ko(name),
                    games,
                    measure.fmt_pct(points / games if games else None),
                    measure.rating_text(fit, name, names[0]) if name != names[0] else "0 (기준)",
                )
            )
        lines += measure.markdown_table(["가문", "판 수", "득점률", f"{names[0]} 대비 Elo [95% 구간]"], rows)
        lines += [""]
        lines += measure.markdown_table(
            ["대진 (앞 가문 기준)", "판 수", "승무패", "득점률", "무승부율", "Elo 차 [95% 구간]"],
            [
                (
                    f"{a} 대 {b}",
                    s["games"],
                    f"+{s['wins']} ={s['draws']} -{s['losses']}",
                    measure.fmt_pct(s["score"]),
                    measure.fmt_pct(s["draw_rate"]),
                    elo.format_elo(s),
                )
                for a, b, s in results[condition]["matches"]
            ],
        )
        lines += [""]
    lines += [
        "## 엔진 오류",
        "",
        f"- 불법수 {errors['illegal_move']}건, 크래시 {errors['crash']}건, 응답 없음 {errors['no_response']}건, "
        f"예산 부족패 {errors['budget']}건, 내부 오류 {errors['internal_error']}건, 끝내지 못한 판 {errors['failed_jobs']}건",
        "",
    ]
    lines += measure.cost_lines(all_games)
    measure.write_report(ctx.report_path, lines)
    for condition, ok in zip(conditions, verdicts):
        high, low, diff, _ = spread(results[condition]["fit"], names)
        print(f"balance {condition}: spread {'-' if diff is None else f'{diff:.0f}'} ({high} - {low}) -> {'PASS' if ok else 'FAIL'}")
    return 0 if all(verdicts) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
