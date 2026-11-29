#!/usr/bin/env python3
"""Milestone 3 exchange rates (spec "가문별 예산 환율", docs/m3-families.md 12.4).

For every family the standard player plays at budget multipliers 0.25, 0.5,
1, 2 and 4 (all exchange rates are set to 1.0 while measuring; the
multiplier goes through the player's budget factor). Neighbouring points
play 400 games each (four pairs). The curve is linked to the standard
alpha-beta player at 1x adaptively: every point first plays a 40-game probe
against it, then the point whose probe score is closest to 50% plays 400
games against it. The standard alpha-beta player also plays at 0.5x and 2x
(its neighbours, 400 games each) for the 0.5x / 2x check.

All games are fitted at once (maximum likelihood, alpha-beta 1x = 0). Along
log2(multiplier) the curve is a straight line between neighbouring points;
the multiplier m at which the family reaches 0 is the proposed exchange
rate. Its 95% interval comes from a parametric bootstrap (every match's
results drawn again, 2,000 times, fixed seed) that moves the curve and the
link together. With the proposed rate the predicted gaps to alpha-beta at
0.5x and 2x must be within 150 Elo.

Verdicts: "범위 안" when the interval lies inside 0.25..4, "경계" when it
straddles an end, "범위 밖" only when the whole interval lies outside (on
the 4x side the family's search has to be redesigned, spec "환율의
한계"). Following the measurement rule, the matches that decide a value
are doubled while its interval straddles a line (0.25, 4, +-150), up to
1,600 games and two games per opening (--no-extend: report only).

    .venv/bin/python tools/m3_rates.py --jobs 3
    .venv/bin/python tools/m3_rates.py --families human --games 4 --probe 2 --max-games 4 \\
        --base-budget 300 --jobs 1 --allow-stale-openings

Resumable. Writes reports/m3-rates.md and prints the [budget.exchange_rate]
block to paste into config/league.toml (the tool does not change it).
"""

import math
import os
import random
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "league"))

from cec import budget, elo, families, measure, rates  # noqa: E402
from cec.config import ConfigError  # noqa: E402

RUN = "rates"
ANCHOR_FAMILY = "alphabeta"
ANCHOR = "alphabeta-x1"
LOW_END = 0.25
HIGH_END = 4.0
GAP_LIMIT = 150.0
CHECK_FACTORS = (0.5, 2.0)


def mult_text(permille):
    return f"{permille / 1000:g}"


def label(family, permille):
    return f"{family}-x{mult_text(permille)}"


def player(ctx, family, permille):
    profile = ctx.family_profile(family, "standard")
    return measure.as_player(
        profile, name=label(family, permille), budget_mult_permille=None if permille == 1000 else permille
    )


def referee_nodes(config, base_budget, profile_a, profile_b):
    """Referee nodes of a game of the tool. The multiplier stands for an
    exchange rate, and the league's referee budget leaves the exchange rate
    out (spec "심판 엔진": 가문 환율은 빼고 계산한다), so the referee gets what
    it would get in a league game at that rate: the formula on the players'
    averages without the multiplier. (Through the budget factor the
    multiplier would count: 16B instead of 8B at 4x.) The same holds for the
    alpha-beta 0.5x and 2x points, so every point of every curve is played
    under the same adjudication conditions."""
    averages = [budget.player_budget(p, config, base_budget=base_budget)["average"] for p in (profile_a, profile_b)]
    return budget.referee_budget(config, base_budget, averages)


def curve_match(family, low, high):
    return f"curve/{family}/x{mult_text(low)}-x{mult_text(high)}"


def link_match(family, permille):
    return f"link/{family}/x{mult_text(permille)}"


class Plan:
    """The matches of the run and how many games each one gets."""

    def __init__(self, names, mults, ab_mults, games, probe):
        self.names = names
        self.mults = mults
        self.ab_mults = ab_mults
        self.games = {}
        self.pairs = {}
        for family in names:
            for low, high in zip(mults, mults[1:]):
                key = curve_match(family, low, high)
                self.games[key] = games
                self.pairs[key] = ((family, high), (family, low))
            for m in mults:
                key = link_match(family, m)
                self.games[key] = probe
                self.pairs[key] = ((family, m), (ANCHOR_FAMILY, 1000))
        for low, high in zip(ab_mults, ab_mults[1:]):
            key = curve_match(ANCHOR_FAMILY, low, high)
            self.games[key] = games
            self.pairs[key] = ((ANCHOR_FAMILY, high), (ANCHOR_FAMILY, low))
        self.link = {}

    def jobs(self, ctx, referee_mode):
        jobs = []
        for key in sorted(self.games):
            (fa, ma), (fb, mb) = self.pairs[key]
            a, b = player(ctx, fa, ma), player(ctx, fb, mb)
            jobs += measure.pair_jobs(
                key,
                a,
                b,
                self.games[key],
                ctx.openings,
                ctx.run_seed,
                base_budget=ctx.base_budget,
                referee_mode=referee_mode,
                referee_nodes=referee_nodes(ctx.config, ctx.base_budget, a["profile"], b["profile"]),
            )
        return jobs


def choose_link(mults, probes):
    """The multiplier whose probe score is closest to 50% (ties: the one
    nearer to 1x, then the smaller one)."""
    known = [m for m in mults if probes.get(m) is not None]
    if not known:
        return None
    return min(known, key=lambda m: (abs(probes[m] - 0.5), abs(math.log2(m / 1000)), m))


def curve_points(ratings, family, mults):
    return [(math.log2(m / 1000), ratings[label(family, m)]) for m in mults if label(family, m) in ratings]


def evaluate(ratings, family, mults, ab_mults):
    """Rate (log2), its side, the crossing segment and the predicted gaps
    at 0.5x and 2x from one set of ratings."""
    points = curve_points(ratings, family, mults)
    x, side, segment = rates.crossing(points, 0.0)
    gaps = {}
    ab_points = curve_points(ratings, ANCHOR_FAMILY, ab_mults)
    if x is not None:
        for factor in CHECK_FACTORS:
            own, extra_own = rates.interpolate(points, x + math.log2(factor))
            ref, extra_ref = rates.interpolate(ab_points, math.log2(factor))
            gaps[factor] = (None if own is None or ref is None else own - ref, extra_own or extra_ref)
    return {"x": x, "side": side, "segment": segment, "gaps": gaps, "points": points, "monotone": rates.monotone(points)}


def x_value(result):
    """log2 rate of an evaluation, with +-inf beyond the measured range."""
    if result["x"] is not None:
        return result["x"]
    if result["side"] == "below":
        return -math.inf
    if result["side"] == "above":
        return math.inf
    return None


def family_results(plan, stats, family):
    keys = [k for k in plan.games if k.startswith(f"curve/{family}/") or k.startswith(f"link/{family}/")]
    keys += [k for k in plan.games if k.startswith(f"curve/{ANCHOR_FAMILY}/")]
    out = []
    for key in sorted(keys):
        (fa, ma), (fb, mb) = plan.pairs[key]
        s = stats[key]
        if s["games"]:
            out.append((label(fa, ma), label(fb, mb), s["wins"], s["draws"], s["losses"]))
    return out


def bootstrap_family(plan, stats, family, replicates, seed):
    """Bootstrap values of the log2 rate and of the two predicted gaps."""
    results = family_results(plan, stats, family)
    rng = random.Random(seed)
    xs = []
    gaps = {factor: [] for factor in CHECK_FACTORS}
    for _ in range(replicates):
        sample = rates.resample_results(results, rng)
        ratings = rates.fit_newton(sample, ANCHOR)
        result = evaluate(ratings, family, plan.mults, plan.ab_mults)
        value = x_value(result)
        if value is not None:
            xs.append(value)
        for factor in CHECK_FACTORS:
            gap = result["gaps"].get(factor)
            if gap and gap[0] is not None:
                gaps[factor].append(gap[0])
    xs.sort()
    for factor in CHECK_FACTORS:
        gaps[factor].sort()
    return xs, gaps


def index_of(mults, x):
    """Index of the measured point nearest to log2 multiplier x."""
    return min(range(len(mults)), key=lambda i: abs(math.log2(mults[i] / 1000) - x))


def segment_of(mults, x):
    """The measured points (i, i + 1) of the segment that holds log2
    multiplier x (the end segment when x is outside the curve). A value
    interpolated on a segment depends on both of its ends."""
    logs = [math.log2(m / 1000) for m in mults]
    for i in range(len(logs) - 1):
        if x <= logs[i + 1]:
            return i, i + 1
    return len(logs) - 2, len(logs) - 1


def path_matches(family, mults, i, x):
    """The curve matches from point i (the link) to the segment of log2
    multiplier x, that segment included: every match the value at x
    depends on."""
    if x == -math.inf:
        lo, hi = 0, max(i, 0)
    elif x == math.inf:
        lo, hi = min(i, len(mults) - 1), len(mults) - 1
    else:
        a, b = segment_of(mults, x)
        lo, hi = min(i, a), max(i, b)
    return [curve_match(family, mults[k], mults[k + 1]) for k in range(lo, hi)]


def mults_text(values):
    return ", ".join(f"{v / 1000:g}배" for v in values)


def rate_text(x):
    if x is None:
        return "-"
    if x == math.inf:
        return f"{HIGH_END:g}배 초과"
    if x == -math.inf:
        return f"{LOW_END:g}배 미만"
    return f"{2 ** x:.2f}배"


def main(argv=None):
    parser = measure.parser_for(__doc__.splitlines()[0], default_games=400)
    measure.add_families_argument(parser, default="human,knowledge,mcts,planner",
                                  help_text="families to calibrate (default: the four new families)")
    parser.add_argument("--mults", default="0.25,0.5,1,2,4", help="budget multipliers of each family's curve")
    parser.add_argument("--ab-mults", default="0.5,1,2", help="budget multipliers of the alpha-beta curve")
    parser.add_argument("--probe", type=int, default=40, help="games of each probe against alpha-beta 1x")
    parser.add_argument("--max-games", type=int, default=measure.MAX_MATCH_GAMES)
    parser.add_argument("--bootstrap", type=int, default=2000, help="bootstrap replicates")
    parser.add_argument("--no-extend", action="store_true", help="do not double matches, only report")
    parser.add_argument("--referee", default="on_demand", choices=("on_demand", "every_move"))
    args = parser.parse_args(argv)
    if args.family:
        raise ConfigError("m3_rates.py takes --families, not --family")
    ctx = measure.Context(args, "rates", milestone="m3")
    configured = ctx.config.exchange_rates()
    # Every rate is 1.0 while measuring: the multiplier is the player's own.
    ctx.config = ctx.config.with_overrides(
        {"budget": {"exchange_rate": {name: 1.0 for name in ctx.config.data["budget"].get("exchange_rate", {})}}}
    )
    names = [n for n in families.parse_families(args.families, ctx.config) if n != ANCHOR_FAMILY]
    if not names:
        raise ConfigError("no family to calibrate (alpha-beta is the reference)")
    mults = sorted({int(round(float(v) * 1000)) for v in args.mults.split(",") if v.strip()})
    ab_mults = sorted({int(round(float(v) * 1000)) for v in args.ab_mults.split(",") if v.strip()} | {1000})
    if len(mults) < 2:
        raise ConfigError("--mults needs at least two multipliers")
    if args.games % 2 or args.probe % 2 or args.probe > args.games:
        raise ConfigError("--games and --probe must be even, and --probe must not exceed --games")
    run = ctx.run_name(RUN, args.referee, ",".join(names), mults, ab_mults, args.probe)
    plan = Plan(names, mults, ab_mults, args.games, args.probe)
    extended_log = []

    def read_stats():
        out = {}
        with ctx.store() as store:
            run_id = store.get_run(run)["id"]
            rows = []
            for key, count in plan.games.items():
                s, games = measure.planned_stats(store, run_id, key, count)
                out[key] = s
                rows += games
            errors = measure.error_summary(store, run_id)
        return out, rows, errors

    while True:
        ctx.run(plan.jobs(ctx, args.referee), run)
        stats, rows, errors = read_stats()
        changed = False
        for family in names:
            if family in plan.link:
                continue
            if any(stats[link_match(family, m)]["games"] < plan.games[link_match(family, m)] for m in mults):
                # A probe is incomplete (a failed game): no choice on partial data.
                continue
            probes = {m: stats[link_match(family, m)]["score"] for m in mults}
            chosen = choose_link(mults, probes)
            if chosen is not None:
                plan.link[family] = chosen
                key = link_match(family, chosen)
                plan.games[key] = max(plan.games[key], args.games)
                changed = True
        if changed:
            continue
        fit, results = measure.fit_matches(
            [(label(*plan.pairs[k][0]), label(*plan.pairs[k][1]), stats[k]) for k in sorted(plan.games)], anchor=ANCHOR
        )
        outcome = {}
        for index, family in enumerate(names):
            point = evaluate(fit["ratings"], family, mults, ab_mults)
            xs, gaps = bootstrap_family(plan, stats, family, args.bootstrap, args.seed + index)
            outcome[family] = {"point": point, "xs": xs, "gaps": gaps, "x_ci": rates.interval_of(xs),
                               "gap_ci": {f: rates.interval_of(gaps[f]) for f in CHECK_FACTORS}}
        if args.no_extend:
            break
        to_double = set()
        incomplete = {k for k, count in plan.games.items() if stats[k]["games"] < count}
        for family in names:
            if family not in plan.link or any(k.split("/")[1] in (family, ANCHOR_FAMILY) for k in incomplete):
                continue
            o = outcome[family]
            lo, hi = o["x_ci"]
            link_index = mults.index(plan.link[family])
            if lo is not None and any(rates.straddles(lo, hi, math.log2(end)) for end in (LOW_END, HIGH_END)):
                x = x_value(o["point"])
                to_double.add(link_match(family, plan.link[family]))
                to_double.update(path_matches(family, mults, link_index, math.inf if x is None else x))
            for factor in CHECK_FACTORS:
                glo, ghi = o["gap_ci"][factor]
                if glo is None or o["point"]["x"] is None:
                    continue
                if rates.straddles(glo, ghi, GAP_LIMIT) or rates.straddles(glo, ghi, -GAP_LIMIT):
                    to_double.add(link_match(family, plan.link[family]))
                    to_double.update(path_matches(family, mults, link_index, o["point"]["x"] + math.log2(factor)))
                    to_double.update(
                        path_matches(ANCHOR_FAMILY, ab_mults, ab_mults.index(1000), math.log2(factor))
                    )
        ceiling = measure.max_match_games(ctx.openings, args.max_games)
        ceiling -= ceiling % 2
        grown = False
        for key in sorted(to_double):
            if plan.games[key] < ceiling:
                plan.games[key] = min(ceiling, plan.games[key] * 2)
                extended_log.append(f"{key} → {plan.games[key]:,}판")
                grown = True
        if not grown:
            break

    # -- report -------------------------------------------------------------------------
    lines = measure.header_lines(
        "마일스톤 3 가문 환율 리포트",
        ctx,
        len(rows),
        extra=[
            ("측정한 가문", ", ".join(families.family_ko(n) for n in names)),
            ("설정의 환율", ", ".join(f"{k} {v / 1000:g}" for k, v in configured.items() if k != "default")
             + " (측정 중에는 모두 1.0으로 덮어쓰고, 배율은 선수의 예산 배율로 줍니다)"),
            ("곡선의 점", mults_text(mults) + f"; 알파베타는 {mults_text(ab_mults)}"),
            ("대진", f"이웃 점끼리 {args.games}판, 알파베타 1배와의 시험 대국 {args.probe}판씩, 득점률이 50%에 가장 가까운 점이 "
                     f"알파베타 1배와 {args.games}판"),
            ("구간", f"모수 부트스트랩 {args.bootstrap:,}번(고정 시드)의 2.5%와 97.5% 점"),
            ("심판 방식", args.referee),
        ],
    )
    lines += ["## 결론", ""]
    block = ["[budget.exchange_rate]"]
    verdicts = {}
    for family in names:
        o = outcome[family]
        x = x_value(o["point"])
        lo, hi = o["x_ci"]
        if lo is None:
            verdict = "측정 없음"
        elif hi < math.log2(LOW_END):
            verdict = f"범위 밖 ({LOW_END:g}배에서도 알파베타 표준 선수보다 강함)"
        elif lo > math.log2(HIGH_END):
            verdict = f"범위 밖 ({HIGH_END:g}배로도 알파베타 표준 선수에 못 미침): 탐색 설계를 고쳐야 함"
        elif rates.straddles(lo, hi, math.log2(LOW_END)) or rates.straddles(lo, hi, math.log2(HIGH_END)):
            verdict = "경계 (구간이 0.25~4배의 끝에 걸침)"
        else:
            verdict = "범위 안"
        gap_words = []
        gaps_ok = True
        for factor in CHECK_FACTORS:
            gap = o["point"]["gaps"].get(factor)
            glo, ghi = o["gap_ci"][factor]
            if not gap or gap[0] is None:
                gap_words.append(f"{factor:g}배 차 -")
                gaps_ok = False
                continue
            ok = abs(gap[0]) <= GAP_LIMIT
            gaps_ok = gaps_ok and ok
            interval = "" if glo is None else f" [{glo:+.0f}, {ghi:+.0f}]"
            gap_words.append(
                f"{factor:g}배 예상 차 {gap[0]:+.0f}{interval}" + (" (곡선 밖으로 늘인 값)" if gap[1] else "") + (" 통과" if ok else " 기준 밖")
            )
        verdicts[family] = verdict == "범위 안" and gaps_ok
        interval = "-" if lo is None else f"{rate_text(lo)} ~ {rate_text(hi)}"
        lines.append(
            f"- {families.family_ko(family)}: 제안 환율 **{rate_text(x)}** (95% 구간 {interval}), {verdict}. "
            + "; ".join(gap_words)
            + ("" if o["point"]["monotone"] else ". 곡선이 단조롭지 않습니다(점마다의 판 수를 늘려야 함)")
            + "."
        )
        if x is not None and math.isfinite(x):
            value = min(HIGH_END, max(LOW_END, 2 ** x))
            block.append(f"{family} = {value:.3f}")
        else:
            block.append(f"# {family}: 범위 밖, 측정값 없음")
    lines += [
        "- 0.5배·2배 예상 차는 그 가문을 (제안 환율 × 0.5 또는 2)배로 둔 값에서 알파베타의 0.5배 또는 2배 값을 뺀 것이고, 기준은 ±150 Elo입니다.",
        "",
        "설정에 붙일 블록입니다(도구는 설정 파일을 고치지 않습니다):",
        "",
        "```toml",
        *block,
        "```",
        "",
    ]
    if extended_log:
        lines += ["판 수를 늘린 대진: " + ", ".join(extended_log), ""]
    for family in names:
        o = outcome[family]
        lines += [f"## {families.family_ko(family)}", ""]
        rows_out = []
        for m in mults:
            key = link_match(family, m)
            s = stats[key]
            rows_out.append(
                (
                    f"{m / 1000:g}배",
                    measure.rating_text(fit, label(family, m), ANCHOR),
                    f"{s['games']}판, 득점률 {measure.fmt_pct(s['score'])}" + (" (연결)" if plan.link.get(family) == m else ""),
                )
            )
        lines += measure.markdown_table(["예산 배율", "알파베타 1배 대비 Elo [95% 구간]", "알파베타 1배와의 대국"], rows_out)
        lines += [""]
        lines += measure.markdown_table(
            ["이웃 대진 (높은 배율 기준)", "판 수", "승무패", "Elo 차 [95% 구간]"],
            [
                (f"{high / 1000:g}배 대 {low / 1000:g}배", stats[k]["games"],
                 f"+{stats[k]['wins']} ={stats[k]['draws']} -{stats[k]['losses']}", elo.format_elo(stats[k]))
                for low, high in zip(mults, mults[1:])
                for k in [curve_match(family, low, high)]
            ],
        )
        lines += [""]
    lines += ["## 알파베타 곡선", ""]
    lines += measure.markdown_table(
        ["예산 배율", "알파베타 1배 대비 Elo [95% 구간]"],
        [(f"{m / 1000:g}배", measure.rating_text(fit, label(ANCHOR_FAMILY, m), ANCHOR) if m != 1000 else "0 (기준)") for m in ab_mults],
    )
    lines += [
        "",
        "## 엔진 오류",
        "",
        f"- 불법수 {errors['illegal_move']}건, 크래시 {errors['crash']}건, 응답 없음 {errors['no_response']}건, "
        f"예산 부족패 {errors['budget']}건, 내부 오류 {errors['internal_error']}건, 끝내지 못한 판 {errors['failed_jobs']}건",
        "",
    ]
    lines += measure.cost_lines(rows)
    measure.write_report(ctx.report_path, lines)
    print("\n".join(block))
    for family in names:
        print(f"{family}: rate {rate_text(x_value(outcome[family]['point']))} -> {'OK' if verdicts[family] else 'CHECK'}")
    return 0 if all(verdicts.values()) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
