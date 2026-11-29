#!/usr/bin/env python3
"""Milestone 3 planner statistics (spec "가문 구별 검증": "계획형은 계획 유지
길이와 계획에 맞는 수의 비율을 통계로 낸다").

Reads stored games (default: the trial league, data/m3/league.sqlite) and,
for every side played by a planner, the plan line the engine printed with
each move (`info string plan=... plantarget=... planage=... planchange=...
planfit=...`, kept in `moves.extras`). Reports:

* plan persistence: runs of consecutive own moves under the same plan
  (mean, median, distribution); runs cut off by the end of the game apart;
* how often each plan is used, and plan changes per game;
* the share of plan-fitting moves (planfit=1) among own moves that are not
  opening-knowledge moves and have a plan.

No verdict: the spec asks for the statistics only.

    .venv/bin/python tools/m3_plans.py
    .venv/bin/python tools/m3_plans.py --db data/m3/league.sqlite,data/m3/balance.sqlite --family planner

Writes reports/m3-plans.md.
"""

import argparse
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "league"))

from cec import families, measure  # noqa: E402
from cec.config import Config, ConfigError  # noqa: E402
from cec.store import Store  # noqa: E402


def interval_text(ci, fmt):
    low, high = ci
    return "" if low is None else f" [{fmt(low)}, {fmt(high)}]"


def collect(paths, family, run_prefix, pool=False):
    """Plan sequences of the `family` sides of the run whose name starts
    with `run_prefix` (one run per database unless `pool`). Also the games,
    binaries, run names and the B and exchange rates of those runs."""
    sequences = []
    games = 0
    binaries = set()
    names = set()
    conditions = set()
    for path in paths:
        if not os.path.exists(path):
            raise ConfigError(f"database {path} not found")
        with Store(path, readonly=True) as store:
            runs = families.select_runs(store, run_prefix, pool, label=path)
            for row in store.db.execute("SELECT * FROM runs").fetchall():
                if row["id"] in runs:
                    snapshot = json.loads(row["config_json"] or "{}") if "config_json" in row.keys() else {}
                    rates = snapshot.get("budget", {}).get("exchange_rate", {})
                    base = row["base_budget"] if "base_budget" in row.keys() else None
                    conditions.add((base, json.dumps(rates, sort_keys=True)))
            for game in store.games():
                if game["run_id"] not in runs:
                    continue
                sides = families.plan_sequences(store, game, family)
                if sides:
                    games += 1
                    names.add(runs[game["run_id"]])
                    binaries.add(game["engine_binary"])
                    sequences += sides
    return sequences, games, binaries, sorted(names), sorted(conditions, key=str)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", default=None, help="databases, comma-separated (default data/m3/league.sqlite)")
    parser.add_argument("--runs", default="league-",
                        help="the run whose name starts with this (one run per database unless --pool-runs)")
    parser.add_argument("--pool-runs", action="store_true", help="pool every matching run (mixes conditions)")
    parser.add_argument("--family", default="planner", help="family whose plan lines are read")
    parser.add_argument("--config", default=None)
    parser.add_argument("--report", default=None, help="default reports/m3-plans.md")
    parser.add_argument("--date", default=None)
    args = parser.parse_args(argv)
    config = Config.load(args.config)
    paths = [os.path.abspath(p) for p in (args.db or os.path.join(config.root, "data", "m3", "league.sqlite")).split(",")]
    sequences, games, binaries, run_names, conditions = collect(paths, args.family, args.runs, args.pool_runs)
    stats = families.plan_statistics(sequences)
    p, c, n = stats["persistence"], stats["censored"], stats["none_runs"]
    lines = [f"# 마일스톤 3 계획형 통계 ({families.family_ko(args.family)})", ""]
    lines += measure.markdown_table(
        ["항목", "값"],
        [
            ("작성일", args.date or time.strftime("%Y-%m-%d")),
            ("기보", ", ".join(f"`{measure.display_path(path, config.root)}`" for path in paths)
             + (f" (실행 이름이 `{args.runs}`로 시작하는 것만)" if args.runs else "")),
            ("실행", ", ".join(f"`{r}`" for r in run_names) or "-"),
            ("B와 가문 환율", "; ".join(f"B = {base if base is not None else '?'}, 환율 {rates}" for base, rates in conditions) or "-"),
            ("엔진 실행 파일", ", ".join(f"`{b[:16]}`" for b in sorted(binaries)) or "-"),
            ("계획형 쪽 판 수", f"{stats['sides']:,} (판 {games:,}개)"),
            ("자기 수", f"{stats['moves']:,} (계획 줄이 있는 수 {stats['moves_with_line']:,})"),
        ],
    )
    lines += ["", "## 요약", ""]
    if not stats["moves_with_line"]:
        lines += ["계획 줄이 있는 수가 없습니다.", ""]
    else:
        lines += [
            f"- 계획 유지 길이(자기 수 단위, 계획 없음 제외): 끝난 구간 {p['count']:,}개, 평균 **{measure.fmt_num(p['mean'], 2)}**"
            + interval_text(stats["persistence_ci"], lambda v: f"{v:.2f}")
            + f", 중앙값 {measure.fmt_num(p['median'], 1)}, 최대 {p['max'] if p['max'] is not None else '-'}.",
            f"- 판이 끝나 끊긴 구간: {c['count']:,}개, 평균 {measure.fmt_num(c['mean'], 2)}. 이 구간은 위 통계에 넣지 않았습니다.",
            f"- 계획 없음(`none`)이 이어진 구간: {n['count']:,}개, 평균 {measure.fmt_num(n['mean'], 2)}.",
            f"- 판당 계획 변경(`planchange=1`, 판의 첫 계획 포함): {measure.fmt_num(stats['changes_per_side'], 2)}회.",
            f"- 계획에 맞는 수의 비율(`planfit=1`, 오프닝 지식 수와 계획 없음 제외): **{measure.fmt_pct(stats['fit_ratio'])}**"
            + interval_text(stats["fit_ci"], lambda v: f"{v * 100:.1f}%")
            + f" ({stats['fit_moves']:,}수).",
            "- 대괄호는 95% 구간입니다. 한 판의 같은 쪽 수끼리는 독립이 아니므로 판의 한쪽을 단위로 계산했습니다.",
            "",
            "## 계획 유지 길이의 분포 (끝난 구간)",
            "",
        ]
        lines += measure.markdown_table(["길이 (자기 수)", "구간 수"], stats["histogram"])
        lines += ["", "## 계획별", ""]
        lines += measure.markdown_table(
            ["계획", "수", "쓰인 비율", "계획에 맞는 수의 비율 (수)"],
            [
                (
                    f"{families.PLAN_KO.get(plan, plan)} (`{plan}`)",
                    stats["usage_counts"][plan],
                    measure.fmt_pct(share),
                    (lambda entry: f"{measure.fmt_pct(entry[1])} ({entry[0]:,})")(stats["fit_by_plan"].get(plan, (0, None))),
                )
                for plan, share in stats["usage"].items()
            ],
        )
        lines.append("")
    report = args.report or os.path.join(config.root, "reports", "m3-plans.md")
    measure.write_report(report, lines)
    print(f"plans: {stats['sides']} sides, persistence mean {measure.fmt_num(p['mean'], 2)}, fit {measure.fmt_pct(stats['fit_ratio'])}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
