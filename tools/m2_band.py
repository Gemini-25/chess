#!/usr/bin/env python3
"""Milestone 2 strength band, first measurement (alpha-beta only).

Players with all abilities at 5, 10 and 15 play each other with the league
adjudication and the referee on every move. The report gives the draw rate
(target 15-40%), the confirmed blunder / sacrifice / reversal events per
game (target 1-4), accuracy per player, and the projected time of the 720
games of a regular season on 7 concurrent games.

    .venv/bin/python tools/m2_band.py --games 240 --jobs 3

Resumable. Writes reports/m2-band.md.
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "league"))

from cec import elo, measure  # noqa: E402
from cec.config import ConfigError  # noqa: E402
from cec.events import EVENT_KINDS  # noqa: E402

RUN = "band"
PLAYERS = ("all5", "standard", "all15")
EVENT_KO = {"blunder": "블런더", "sacrifice": "희생", "reversal": "역전"}
LEAGUE_GAMES = 720
LEAGUE_WORKERS = 7


def main(argv=None):
    parser = measure.parser_for(__doc__.splitlines()[0], default_games=240)
    parser.add_argument("--players", default=",".join(PLAYERS), help="test profiles of the trial league")
    args = parser.parse_args(argv)
    ctx = measure.Context(args, "band")
    names = [n.strip() for n in args.players.split(",") if n.strip()]
    if len(names) < 2:
        raise ConfigError("--players needs at least two profiles")
    pairs = [(a, b) for i, a in enumerate(names) for b in names[i + 1 :]]
    per_pair = max(2, (args.games // len(pairs)) // 2 * 2)

    jobs = []
    for a, b in pairs:
        jobs += measure.pair_jobs(
            f"band/{a}-{b}",
            measure.as_player(ctx.profile(a)),
            measure.as_player(ctx.profile(b)),
            per_pair,
            ctx.openings,
            ctx.run_seed,
            base_budget=ctx.base_budget,
            referee_mode="every_move",
        )
    # One run per set of settings (see measure.Context.run_name).
    run = ctx.run_name(RUN)
    summary = ctx.run(jobs, run)

    wanted = {job["job_id"] for job in jobs}
    with ctx.store() as store:
        run_id = store.get_run(run)["id"]
        games = [g for g in store.games(run_id) if g["job_id"] in wanted]
        ids = {g["id"]: g for g in games}
        events = [e for e in store.events(run_id=run_id) if e["game_id"] in ids]
        errors = measure.error_summary(store, run_id)
        pair_stats = {
            (a, b): elo.match_stats(measure.match_clusters(measure.match_games(store, run_id, f"band/{a}-{b}")))
            for a, b in pairs
        }
        # Accuracy: mean loss per move of each player (referee's view).
        accuracy = {}
        for row in store.db.execute(
            "SELECT CASE WHEN m.side = 'w' THEN g.white_name ELSE g.black_name END AS name, "
            "COUNT(m.loss_cp), AVG(m.loss_cp) FROM moves m JOIN games g ON g.id = m.game_id "
            "WHERE g.run_id = ? AND m.loss_cp IS NOT NULL GROUP BY name",
            (run_id,),
        ):
            accuracy[row[0]] = (row[1], row[2])

    count = len(games)
    if count == 0:
        raise ConfigError("no games were played")
    draws = sum(1 for g in games if g["result"] == "1/2-1/2")
    draw_rate = draws / count
    confirmed = {kind: 0 for kind in EVENT_KINDS}
    rejected = {kind: 0 for kind in EVENT_KINDS}
    per_game = {g["id"]: 0 for g in games}
    for event in events:
        if event["kind"] not in confirmed:
            continue
        if event["confirmed"]:
            confirmed[event["kind"]] += 1
            per_game[event["game_id"]] += 1
        else:
            rejected[event["kind"]] += 1
    total_events = sum(confirmed.values())
    events_per_game, events_lo, events_hi = elo.mean_interval(per_game.values())
    draw_lo, draw_hi = elo.wilson_interval(draws, count)
    quiet_games = sum(1 for n in per_game.values() if n == 0)
    timing = measure.timing_summary(games)
    # CPU seconds per game when the platform reports them, else wall time.
    game_seconds = timing["cpu_per_game_s"] if timing["cpu_per_game_s"] is not None else timing["per_game_s"]
    seconds_kind = "CPU" if timing["cpu_per_game_s"] is not None else "벽시계"
    projected_hours = LEAGUE_GAMES * game_seconds / LEAGUE_WORKERS / 3600.0
    draw_ok = 0.15 <= draw_rate <= 0.40
    events_ok = 1.0 <= events_per_game <= 4.0
    speed_ok = projected_hours <= 3.0

    def mark(ok):
        return "범위 안" if ok else "범위 밖"

    lines = measure.header_lines(
        measure.tool_title(ctx, "마일스톤 2 강도 대역 1차 리포트", "강도 대역 리포트"),
        ctx,
        count,
        extra=[
            ("참가 선수", ", ".join(f"`{n}`" for n in names) + f" (가문 {ctx.family_name()})"),
            ("대진", f"쌍마다 {per_pair}판 (같은 오프닝에서 흑백을 바꾼 2판씩)"),
            ("심판", "매 수 심판, 리그와 같은 기권·무승부 판정, 이벤트 재확인 포함"),
        ],
    )
    lines += [
        "## 결론",
        "",
        f"- 무승부율: **{draw_rate * 100:.1f}%** ({draws}/{count}판, 95% 구간 {draw_lo * 100:.1f}~{draw_hi * 100:.1f}%). "
        f"목표 15~40%: {mark(draw_ok)}.",
        f"- 판당 주요 해설 이벤트(블런더·희생·역전, 재확인 통과분): **{events_per_game:.2f}건**"
        + (f" (95% 구간 {events_lo:.2f}~{events_hi:.2f})" if events_lo is not None else "")
        + f". 목표 1~4건: {mark(events_ok)}.",
        f"- 정규 리그 {LEAGUE_GAMES}판을 동시 {LEAGUE_WORKERS}판으로 둘 때의 예상 시간: **{projected_hours:.2f}시간**. "
        f"목표 3시간 이내: {mark(speed_ok)}.",
        "- 알파베타 가문만으로 잰 1차 값입니다. 가문 균형을 포함한 네 조건은 마일스톤 3의 시험 리그에서 다시 잽니다.",
        "",
        "## 이벤트",
        "",
    ]
    lines += measure.markdown_table(
        ["이벤트", "확정 건수", "판당", "재확인에서 탈락"],
        [
            (EVENT_KO[kind], confirmed[kind], f"{confirmed[kind] / count:.2f}", rejected[kind] if kind != "reversal" else "-")
            for kind in EVENT_KINDS
        ]
        + [("합계", total_events, f"{events_per_game:.2f}", sum(rejected.values()))],
    )
    lines += [
        "",
        f"- 이벤트가 한 건도 없는 판: {quiet_games}판 ({quiet_games / count * 100:.1f}%)",
        "- 블런더와 희생은 그 판 심판 예산의 8배로 둔 수 직전과 직후를 다시 탐색해 확인된 것만 셉니다. 역전은 재확인 대상이 아닙니다.",
        "",
        "## 대진별 결과",
        "",
    ]
    lines += measure.markdown_table(
        ["대진 (앞 선수 기준)", "판 수", "승무패", "득점률", "무승부율", "Elo 차 [95% 구간]"],
        [
            (
                f"{a} 대 {b}",
                s["games"],
                f"+{s['wins']} ={s['draws']} -{s['losses']}",
                measure.fmt_pct(s["score"]),
                measure.fmt_pct(s["draw_rate"]),
                elo.format_elo(s),
            )
            for (a, b), s in pair_stats.items()
        ],
    )
    lines += ["", "## 선수별 정확도", ""]
    lines += measure.markdown_table(
        ["선수", "수", "수당 평균 손실 (센티폰)"],
        [(name, n, f"{avg:.1f}") for name, (n, avg) in sorted(accuracy.items())] or [("-", 0, "-")],
    )
    lines += [
        "",
        "손실은 심판이 본 직전 포지션의 값에서 둔 뒤의 값을 뺀 것이고(0 아래는 0), "
        f"평가값은 ±{int(ctx.config.events.get('accuracy_clamp_cp', 1000)) / 100:g}폰으로 잘라 계산했습니다.",
        "",
        "## 종료 사유",
        "",
    ]
    lines += measure.markdown_table(["사유", "판 수"], list(measure.termination_counts(games).items()))
    lines += [
        "",
        "## 속도",
        "",
        f"- 판당 평균 {timing['per_game_s']:.2f}초, 평균 {timing['plies']:.1f}수, 초당 평균 {timing['nps']:,.0f} 노드 (이 PC, 동시 {ctx.jobs}판)",
        f"- 판당 노드: 선수 {timing['player_nodes'] / count:,.0f}, 심판 {timing['referee_nodes'] / count:,.0f}",
        f"- 예상 시간 = {LEAGUE_GAMES}판 × 판당 {game_seconds:.2f}초({seconds_kind} 시간) ÷ 동시 {LEAGUE_WORKERS}판 = {projected_hours:.2f}시간. "
        "8코어 PC에서 코어마다 이 PC와 같은 속도가 난다고 가정한 값입니다.",
        f"- 이 측정을 돌린 PC의 CPU 수: {os.cpu_count()}",
        "",
        "## 엔진 오류",
        "",
        f"- 불법수 {errors['illegal_move']}건, 크래시 {errors['crash']}건, 응답 없음 {errors['no_response']}건, "
        f"예산 부족패 {errors['budget']}건, 끝내지 못한 판 {errors['failed_jobs']}건",
        "",
    ]
    lines += measure.cost_lines(games)
    measure.write_report(ctx.report_path, lines)
    print(
        f"band: {count} games, draw rate {draw_rate * 100:.1f}%, events/game {events_per_game:.2f}, "
        f"projected league time {projected_hours:.2f} h, failed {summary['failed']}"
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
