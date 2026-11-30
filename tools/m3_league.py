#!/usr/bin/env python3
"""Milestone 3 trial league (spec "강도 대역과 예산 > 시험 리그").

Fifteen players, one per family and level (all abilities 5, 10 and 15,
personality 0), play a round robin: every pair two colour-swapped games on
one opening, four rounds with other openings (840 games). League
adjudication and the referee on every move, as in the league. A pair never
meets twice on one opening; when the opening set has an opening for every
pair and round (420 for 15 players), no opening is used twice in the whole
league.

The report gives the conditions of B that the trial league measures: the
draw rate of the games between players of the same level (spec since
2026-11-30: the 30 same-ability pairs, 240 games; 5-40%, judged on the
measured value and reported with its 95% interval), confirmed commentary
events per game over all games (blunder, sacrifice, reversal; 1-4), the
projected time of the 720 games of a regular league on 7 concurrent games
(3 hours with the referee), and the results by family and by player. The
draw rate of all games is given for reference.

    .venv/bin/python tools/m3_league.py --jobs 3
    .venv/bin/python tools/m3_league.py --families alphabeta,baseline --levels 5,10 --rounds 1 \\
        --base-budget 300 --jobs 1 --allow-stale-openings --db /tmp/smoke.sqlite --report /tmp/smoke.md

Resumable. Writes reports/m3-league.md; the games go to data/m3/league.sqlite
(the source of tools/m3_distinct.py and tools/m3_plans.py). Give smoke tests
their own --db: the source tools refuse a database with several matching
runs instead of pooling them (families.select_runs).
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "league"))

from cec import elo, families, measure  # noqa: E402
from cec.config import ConfigError  # noqa: E402
from cec.events import EVENT_KINDS  # noqa: E402
from cec.seeds import DetRng, derive_seed  # noqa: E402

RUN = "league"
EVENT_KO = {"blunder": "블런더", "sacrifice": "희생", "reversal": "역전"}
LEAGUE_GAMES = 720
LEAGUE_WORKERS = 7
LEAGUE_HOURS = 3.0
# Spec "강도 대역": the draw rate of the same-ability pairs, judged on the
# measured value (the interval is reported, not judged).
DRAW_RANGE = (0.05, 0.40)
EVENT_RANGE = (1.0, 4.0)


def player_levels(roster):
    """{player name: level} for the players whose abilities all have one
    value (every trial league player); other players are left out."""
    levels = {}
    for player in roster:
        values = set(player["abilities"].values())
        if len(values) == 1:
            levels[player["name"]] = values.pop()
    return levels


def equal_level_games(games, levels):
    """The games between two players of the same level (spec: the
    same-ability pairs; in the trial league every family has one player per
    level, so such a pair is always two families)."""
    return [
        g for g in games
        if g["white_name"] in levels and levels[g["white_name"]] == levels.get(g["black_name"])
    ]


def draw_rate(games):
    """(draws, games, rate, low, high) with the 95% Wilson interval; the
    rate and the interval are None without games."""
    count = len(games)
    draws = sum(1 for g in games if g["result"] == "1/2-1/2")
    if count == 0:
        return draws, 0, None, None, None
    low, high = elo.wilson_interval(draws, count)
    return draws, count, draws / count, low, high


def within(value, bounds):
    return value is not None and bounds[0] <= value <= bounds[1]


def schedule(players, rounds, openings, run_seed):
    """Jobs of the trial league: for every pair (in roster order) and
    round two games with colours swapped on one opening. Openings are
    distinct within a pair always, and in the whole league when the set is
    large enough. Returns (jobs, "global" or "per_pair")."""
    pairs = [(a, b) for i, a in enumerate(players) for b in players[i + 1 :]]
    slots = len(pairs) * rounds
    if rounds > len(openings):
        raise ConfigError(f"{rounds} rounds need {rounds} openings per pair, the set has {len(openings)}")
    mode = "global" if slots <= len(openings) else "per_pair"
    order = list(range(len(openings)))
    DetRng(derive_seed(run_seed, "league", "openings")).shuffle(order)
    jobs = []
    for index, (a, b) in enumerate(pairs):
        match = f"league/{a['name']}-{b['name']}"
        if mode == "per_pair":
            pair_order = measure.opening_order(run_seed, match, len(openings))
        for rnd in range(rounds):
            opening = openings[order[rnd * len(pairs) + index]] if mode == "global" else openings[pair_order[rnd]]
            for game in (2 * rnd, 2 * rnd + 1):
                a_white = game % 2 == 0
                jobs.append(
                    {
                        "job_id": f"{match}/{rnd:05d}{'a' if a_white else 'b'}",
                        "white": measure.as_player(a if a_white else b),
                        "black": measure.as_player(b if a_white else a),
                        "opening": {"fen": opening["fen"], "id": opening.get("id")},
                        "seed": derive_seed(run_seed, match, game),
                        "referee_mode": "every_move",
                        "meta": {"match": match, "pair": rnd, "round": rnd, "a": "w" if a_white else "b",
                                 "a_name": a["name"], "b_name": b["name"]},
                    }
                )
    return jobs, mode


def main(argv=None):
    parser = measure.parser_for(__doc__.splitlines()[0], default_games=0)
    measure.add_families_argument(parser)
    parser.add_argument("--levels", default="5,10,15", help="ability levels of the players of each family")
    parser.add_argument("--rounds", type=int, default=4, help="rounds (every pair plays two games per round)")
    args = parser.parse_args(argv)
    if args.family:
        raise ConfigError("m3_league.py takes --families, not --family")
    ctx = measure.Context(args, "league", milestone="m3")
    names = families.parse_families(args.families, ctx.config)
    levels = [int(v) for v in args.levels.split(",") if v.strip()]
    roster = families.trial_league_roster(names, levels)
    if len(roster) < 2:
        raise ConfigError("the league needs at least two players")
    jobs, opening_mode = schedule(roster, args.rounds, ctx.openings, ctx.run_seed)
    for job in jobs:
        job["base_budget"] = ctx.base_budget
    partial = bool(args.games) and args.games < len(jobs)
    if partial:
        jobs = jobs[: args.games]
    run = ctx.run_name(RUN, ",".join(names), levels, args.rounds)
    summary = ctx.run(jobs, run)

    wanted = {job["job_id"] for job in jobs}
    with ctx.store() as store:
        run_id = store.get_run(run)["id"]
        games = [g for g in store.games(run_id) if g["job_id"] in wanted]
        ids = {g["id"] for g in games}
        events = [e for e in store.events(run_id=run_id) if e["game_id"] in ids]
        errors = measure.error_summary(store, run_id)
        # Accuracy over the games of this job list only (a partial run with
        # --games must not count the other games of the run).
        losses = {}
        for game in games:
            for move in store.moves(game["id"]):
                if move["loss_cp"] is None:
                    continue
                name = game["white_name"] if move["side"] == "w" else game["black_name"]
                losses.setdefault(name, []).append(move["loss_cp"])
        accuracy = {name: (len(v), sum(v) / len(v)) for name, v in losses.items()}
    count = len(games)
    if count == 0:
        raise ConfigError("no games were played")

    family_of = {p["name"]: p["family"] for p in roster}
    tally = {}
    results = {}
    for game in games:
        w, b = game["white_name"], game["black_name"]
        score = elo.score_of_result(game["result"], True)
        key = (w, b) if w <= b else (b, w)
        entry = results.setdefault(key, [0, 0, 0])
        if game["result"] == "1/2-1/2":
            entry[1] += 1
        elif (score == 1.0) == (w == key[0]):
            entry[0] += 1
        else:
            entry[2] += 1
        for name, points in ((w, score), (b, 1.0 - score)):
            t = tally.setdefault(name, [0, 0.0, 0, 0.0])
            t[0] += 1
            t[1] += points
            if family_of.get(w) != family_of.get(b):
                t[2] += 1
                t[3] += points
    fit = elo.fit_ratings([(a, b, *v) for (a, b), v in sorted(results.items())], prior_games=0.5)

    levels = player_levels(roster)
    equal_games = equal_level_games(games, levels)
    equal_pairs = {tuple(sorted((g["white_name"], g["black_name"]))) for g in equal_games}
    draws, equal_count, rate, draw_lo, draw_hi = draw_rate(equal_games)
    all_draws, _, all_rate, all_lo, all_hi = draw_rate(games)
    confirmed = {kind: 0 for kind in EVENT_KINDS}
    per_game = {g["id"]: 0 for g in games}
    for event in events:
        if event["kind"] in confirmed and event["confirmed"]:
            confirmed[event["kind"]] += 1
            per_game[event["game_id"]] += 1
    events_per_game, events_lo, events_hi = elo.mean_interval(per_game.values())
    timing = measure.timing_summary(games)
    game_seconds = timing["cpu_per_game_s"] if timing["cpu_per_game_s"] is not None else timing["per_game_s"]
    seconds_kind = "CPU" if timing["cpu_per_game_s"] is not None else "벽시계"
    projected = LEAGUE_GAMES * game_seconds / LEAGUE_WORKERS / 3600.0
    per_game = [
        (g["cpu_ms"] if timing["cpu_per_game_s"] is not None else (g.get("wall_ms") or 0)) / 1000.0 for g in games
    ]
    _, sec_lo, sec_hi = elo.mean_interval(per_game)
    projected_ci = (
        None if sec_lo is None else (LEAGUE_GAMES * sec_lo / LEAGUE_WORKERS / 3600.0, LEAGUE_GAMES * sec_hi / LEAGUE_WORKERS / 3600.0)
    )

    def rating_text(members):
        value, low, high = elo.against_mean_interval(fit, members)
        if value is None:
            return "-"
        return f"{value:+.0f}" + ("" if low is None else f" [{low:+.0f}, {high:+.0f}]")
    draw_ok = within(rate, DRAW_RANGE)
    events_ok = within(events_per_game, EVENT_RANGE)
    speed_ok = projected <= LEAGUE_HOURS

    def mark(ok):
        return "범위 안" if ok else "범위 밖"

    lines = measure.header_lines(
        "마일스톤 3 시험 리그 리포트 (강도 대역)",
        ctx,
        count,
        extra=[
            ("참가 선수", f"{len(roster)}명: " + ", ".join(families.family_ko(n) for n in names) + f" × 능력치 {', '.join(map(str, levels))}, 성향 0"),
            ("대진", f"쌍마다 라운드당 흑백 2판, {args.rounds}라운드 (계획 {len(jobs):,}판)"
             + (" **부분 실행 (--games 로 앞부분만 둠)**" if partial else "")),
            ("오프닝 배정", "리그 전체에서 겹치지 않음" if opening_mode == "global" else
             f"쌍 안에서만 겹치지 않음 (모음 {len(ctx.openings)}개 < 필요 {len(roster) * (len(roster) - 1) // 2 * args.rounds}개)"),
            ("심판", "매 수 심판, 리그와 같은 기권·무승부 판정, 이벤트 재확인 포함"),
        ],
    )
    lines += [
        "## 결론",
        "",
        (
            f"- 능력치가 같은 쌍의 무승부율: **{rate * 100:.1f}%** ({len(equal_pairs)}쌍, {draws}/{equal_count}판, "
            f"95% 구간 {draw_lo * 100:.1f}~{draw_hi * 100:.1f}%). 목표 {DRAW_RANGE[0] * 100:g}~{DRAW_RANGE[1] * 100:g}%: "
            f"{mark(draw_ok)}. 측정값으로 판정하고 구간은 함께 적습니다."
            if equal_count
            else "- 능력치가 같은 쌍의 무승부율: **판 없음** (능력치가 같은 두 선수가 둔 판이 없습니다). "
            f"목표 {DRAW_RANGE[0] * 100:g}~{DRAW_RANGE[1] * 100:g}%: 범위 밖."
        ),
        f"- 참고, 전체 판의 무승부율: {all_rate * 100:.1f}% ({all_draws}/{count}판, 95% 구간 {all_lo * 100:.1f}~{all_hi * 100:.1f}%). 판정에는 쓰지 않습니다.",
        f"- 판당 확정 이벤트(블런더·희생·역전): **{events_per_game:.2f}건**"
        + (f" (95% 구간 {events_lo:.2f}~{events_hi:.2f})" if events_lo is not None else "")
        + f". 전체 {count}판 기준, 목표 {EVENT_RANGE[0]:g}~{EVENT_RANGE[1]:g}건: {mark(events_ok)}.",
        f"- 정규 리그 {LEAGUE_GAMES}판을 동시 {LEAGUE_WORKERS}판으로 둘 때의 예상 시간: **{projected:.2f}시간** "
        + ("" if projected_ci is None else f"(95% 구간 {projected_ci[0]:.2f}~{projected_ci[1]:.2f}시간, ")
        + f"판당 {game_seconds:.1f}초, {seconds_kind} 시간). 목표 {LEAGUE_HOURS:g}시간 이내: {mark(speed_ok)}.",
        "- 가문 균형(표준 선수끼리 100 Elo 이내)은 `tools/m3_balance.py`가 따로 잽니다. 아래 가문별 성적은 참고값입니다.",
        "- 표준 선수의 스톡피시 환산 Elo(명세 \"강도 대역\" 3)는 이 도구가 재지 않습니다. 가문마다 "
        "`tools/m2_bcal.py --family <가문>`이 잽니다(`reports/m3-bcal-<가문>.md`, 오차 범위 포함).",
        "",
        "## 이벤트",
        "",
    ]
    lines += measure.markdown_table(
        ["이벤트", "확정 건수", "판당"],
        [(EVENT_KO[k], confirmed[k], f"{confirmed[k] / count:.2f}") for k in EVENT_KINDS]
        + [("합계", sum(confirmed.values()), f"{events_per_game:.2f}")],
    )
    lines += ["", "## 가문별 성적", ""]
    family_rows = []
    for family in names:
        members = [p["name"] for p in roster if p["family"] == family]
        played = sum(tally.get(m, [0, 0, 0, 0])[2] for m in members)
        points = sum(tally.get(m, [0, 0, 0, 0])[3] for m in members)
        family_rows.append(
            (
                families.family_ko(family),
                played,
                measure.fmt_pct(points / played if played else None),
                rating_text(members),
                "; ".join(f"{m.split('-', 1)[1]} {fit['ratings'][m]:+.0f}" for m in members if m in fit["ratings"]),
            )
        )
    lines += measure.markdown_table(
        ["가문", "다른 가문과의 판 수", "다른 가문 상대 득점률", "선수 레이팅 평균 [95% 구간]", "선수별 레이팅"], family_rows
    )
    lines += [
        "",
        "레이팅은 모든 판을 한꺼번에 맞춘 최대가능도 값이고, 참가 선수 전체의 평균을 0으로 둡니다. "
        "대괄호는 그 평균에 대한 95% 구간입니다(샌드위치 공분산, 정규 근사).",
        "",
        "## 선수별 성적",
        "",
    ]
    lines += measure.markdown_table(
        ["선수", "판 수", "득점률", "레이팅 [95% 구간]", "수당 평균 정확도 손실 (센티폰)"],
        [
            (
                p["name"],
                tally.get(p["name"], [0])[0],
                measure.fmt_pct(tally[p["name"]][1] / tally[p["name"]][0]) if p["name"] in tally else "-",
                rating_text([p["name"]]),
                f"{accuracy[p['name']][1]:.1f}" if p["name"] in accuracy and accuracy[p["name"]][1] is not None else "-",
            )
            for p in roster
        ],
    )
    lines += ["", "## 종료 사유", ""]
    lines += measure.markdown_table(["사유", "판 수"], list(measure.termination_counts(games).items()))
    lines += [
        "",
        "## 속도",
        "",
        f"- 판당 평균 {timing['per_game_s']:.2f}초, 평균 {timing['plies']:.1f}수, 초당 평균 {timing['nps']:,.0f} 노드 (이 PC, 동시 {ctx.jobs}판)",
        f"- 판당 노드: 선수 {timing['player_nodes'] / count:,.0f}, 심판 {timing['referee_nodes'] / count:,.0f}",
        f"- 예상 시간 = {LEAGUE_GAMES}판 × 판당 {game_seconds:.2f}초 ÷ 동시 {LEAGUE_WORKERS}판. 8코어 PC의 코어마다 이 PC와 같은 속도라고 가정한 값입니다.",
        "",
        "## 엔진 오류",
        "",
        f"- 불법수 {errors['illegal_move']}건, 크래시 {errors['crash']}건, 응답 없음 {errors['no_response']}건, "
        f"예산 부족패 {errors['budget']}건, 내부 오류 {errors['internal_error']}건, 끝내지 못한 판 {errors['failed_jobs']}건",
        "",
    ]
    lines += measure.cost_lines(games)
    measure.write_report(ctx.report_path, lines)
    print(
        f"league: {count} games, same-level draw rate "
        + ("-" if rate is None else f"{rate * 100:.1f}%")
        + f" ({equal_count} games), events/game {events_per_game:.2f}, "
        f"projected league time {projected:.2f} h, failed {summary['failed']}"
    )
    return 0 if (draw_ok and events_ok and speed_ok and not partial) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
