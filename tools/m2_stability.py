#!/usr/bin/env python3
"""Stability run: self-play with randomly drawn profiles (every family).

Every game draws both profiles from the whole range (abilities, personality,
awakening stage with flaw and pack level), a tournament multiplier and, in
one game out of ten, the armageddon rules. The run must show no illegal
move, crash, missing answer or budget loss, and the node bookkeeping of
every move is checked again from the stored records.

    .venv/bin/python tools/m2_stability.py --jobs 3              (the full 5,000 games)
    .venv/bin/python tools/m2_stability.py --games 500 --jobs 3  (the 500 games after a build change)

The completion condition of the spec ("안정성") is 5,000 self-play games at
league budget per family, which is the default. A shorter run is reported as
what it is: a partial run that cannot pass the condition, however clean.
The other half of the condition, 1,000 games against Stockfish through an
external UCI tool, is `tools/m2_stockfish_external.py`.

Milestone 3: `--family X` runs one family (reports/m3-stability-X.md, the
per-family condition), `--families league` draws both sides' families from
the league list as well (reports/m3-stability.md; these games show the
families meeting each other and do not count towards 5,000 per family).

    .venv/bin/python tools/m2_stability.py --family human --jobs 3
    .venv/bin/python tools/m2_stability.py --families league --games 500 --jobs 3

Resumable: finished games are skipped. Writes reports/m2-stability.md.
"""

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "league"))

from cec import elo, families as families_mod, measure, profiles  # noqa: E402
from cec.config import ConfigError  # noqa: E402
from cec.seeds import DetRng, derive_seed  # noqa: E402

RUN = "stability"
# Spec "안정성": self-play games per family at league budget.
REQUIRED_GAMES = 5000
# Spec "빌드가 바뀌면": games to repeat after every build change.
REBUILD_GAMES = 500


def build_jobs(ctx, games, talent_permille, referee_mode, families=None):
    """Jobs of the run. With `families` (a list) each side's family is drawn
    from the list as well (milestone 3: mixed-family games)."""
    family = ctx.family_name()
    tournaments = ctx.config.tournament_names()
    jobs = []
    for index in range(games):
        rng = DetRng(derive_seed(ctx.run_seed, "stability-draw", index))
        white = profiles.random_profile(rng, f"random-{index:05d}-w", family, talent_permille, families=families)
        black = profiles.random_profile(rng, f"random-{index:05d}-b", family, talent_permille, families=families)
        opening = rng.choice(ctx.openings)
        tournament = rng.choice(tournaments)
        armageddon = rng.chance(100)
        jobs.append(
            {
                "job_id": f"stability/{index:05d}",
                "white": {"profile": white},
                "black": {"profile": black},
                "opening": {"fen": opening["fen"], "id": opening.get("id")},
                "seed": derive_seed(ctx.run_seed, "stability-game", index),
                "tournament": tournament,
                "armageddon": armageddon,
                "referee_mode": referee_mode,
                "base_budget": ctx.base_budget,
                "meta": {
                    "tournament": tournament,
                    "armageddon": armageddon,
                    "white_stage": profiles.talent_stage(white),
                    "black_stage": profiles.talent_stage(black),
                    "white_flaw": profiles.talent_flaw(white),
                    "black_flaw": profiles.talent_flaw(black),
                    "white_family": white["family"],
                    "black_family": black["family"],
                },
            }
        )
    return jobs


def main(argv=None):
    parser = measure.parser_for(__doc__.splitlines()[0], default_games=REQUIRED_GAMES)
    parser.add_argument("--talent-permille", type=int, default=400, help="share of awakened profiles")
    parser.add_argument("--referee", default="on_demand", choices=("on_demand", "every_move", "off"))
    parser.add_argument(
        "--check-allowance",
        action="store_true",
        help="also compare each move with the per-move allowance min(remaining, remaining/k + increment)",
    )
    parser.add_argument(
        "--families",
        default=None,
        help='draw each side\'s family as well, from this comma-separated list or "league"/"all" '
        "(mixed runs do not count towards the per-family condition)",
    )
    args = parser.parse_args(argv)
    if args.families and args.family:
        raise ConfigError("give --family or --families, not both")
    ctx = measure.Context(args, "stability", milestone="m3" if args.families else None)
    mixed = families_mod.parse_families(args.families, ctx.config) if args.families else None
    if mixed is not None and len(mixed) < 2:
        # One family is the per-family condition, and its games are those of
        # --family (drawing the family shifts every later draw).
        raise ConfigError(f"--families {args.families!r} names one family; use --family {mixed[0] if mixed else '<name>'}")
    jobs = build_jobs(ctx, args.games, args.talent_permille, args.referee, mixed)
    # One run per set of settings (see measure.Context.run_name).
    extra = (args.referee, args.talent_permille) + ((",".join(mixed),) if mixed else ())
    run = ctx.run_name(RUN, *extra)
    summary = ctx.run(jobs, run)

    with ctx.store() as store:
        run_id = store.get_run(run)["id"]
        wanted = {job["job_id"] for job in jobs}
        games = [g for g in store.games(run_id) if g["job_id"] in wanted]
        errors = measure.error_summary(store, run_id)
        violations = []
        moves_checked = 0
        book_moves = 0
        for game in games:
            violations.extend(measure.check_bookkeeping(store, game, strict_allowance=args.check_allowance))
            row = store.db.execute(
                "SELECT COUNT(*), COALESCE(SUM(book), 0) FROM moves WHERE game_id = ?", (game["id"],)
            ).fetchone()
            moves_checked += row[0]
            book_moves += row[1]
        failures = store.failures(run_id)

    stage_counts = {0: 0, 1: 0, 2: 0, 3: 0}
    family_counts = {}
    flaw_counts = {}
    tournaments = {}
    armageddon = 0
    for game in games:
        meta = json.loads(game["meta_json"] or "{}")
        for side in ("white", "black"):
            name = meta.get(f"{side}_family") or ctx.family_name()
            family_counts[name] = family_counts.get(name, 0) + 1
            stage = meta.get(f"{side}_stage", 0)
            stage_counts[stage] = stage_counts.get(stage, 0) + 1
            if stage:
                flaw = meta.get(f"{side}_flaw", "none")
                flaw_counts[flaw] = flaw_counts.get(flaw, 0) + 1
        tournaments[meta.get("tournament")] = tournaments.get(meta.get("tournament"), 0) + 1
        armageddon += 1 if meta.get("armageddon") else 0

    error_total = sum(errors[kind] for kind in measure.ERROR_KINDS)
    # Games with any engine error: lost by one, or replayed after one.
    error_games = sum(
        1 for g in games if g["attempts"] > 1 or g["termination"] in ("illegal_move", "budget", "crash", "no_response", "protocol")
    )
    clean = (
        len(games) == len(jobs)
        and error_total == 0
        and not violations
        and errors["failed_jobs"] == 0
        and errors["replayed_games"] == 0
    )
    # The condition itself needs the full number of games at league budget.
    league_budget = ctx.base_budget == ctx.league_base_budget
    # A mixed-family run is not the per-family condition (5,000 games of one
    # family); it only adds games where the families meet.
    full = len(games) >= REQUIRED_GAMES and league_budget and not (mixed and len(mixed) > 1)
    passed = clean and full
    if not clean:
        verdict = "**실패.** "
    elif full:
        verdict = "**통과.** "
    else:
        reasons = []
        if len(games) < REQUIRED_GAMES:
            reasons.append(f"완료 조건 {REQUIRED_GAMES:,}판 중 {len(games):,}판만 둠")
        if not league_budget:
            reasons.append("리그 예산이 아님")
        if mixed and len(mixed) > 1:
            reasons.append("가문을 섞은 실행은 가문당 5,000판 조건에 세지 않음")
        verdict = (
            "**부분 실행 (오류 없음, 완료 조건은 아직 미충족: " + ", ".join(reasons) + ").** "
        )

    if mixed:
        title = "마일스톤 3 안정성 리포트 (가문을 섞은 자체 대국)"
        family_text = "판마다 양쪽 가문도 뽑음: " + ", ".join(mixed)
    else:
        title = measure.tool_title(ctx, "마일스톤 2 안정성 리포트", "안정성 리포트")
        family_text = ctx.family_name()
    lines = measure.header_lines(
        title,
        ctx,
        len(games),
        extra=[
            ("심판 방식", args.referee),
            ("각성 프로필 비율", f"{args.talent_permille / 10:.0f}%"),
            ("가문", family_text),
        ],
    )
    lines += [
        "## 결론",
        "",
        verdict
        + f"계획한 {len(jobs):,}판 중 {len(games):,}판을 두었고, 엔진 오류 {error_total}건, "
        f"다시 둔 판 {errors['replayed_games']}건, 끝내지 못한 판 {errors['failed_jobs']}건, "
        f"노드 장부 불일치 {len(violations)}건입니다.",
    ]
    if games:
        _, upper = elo.wilson_interval(error_games, len(games))
        lines.append(
            f"엔진 오류가 있었던 판은 {error_games}판이고, 그 비율의 95% 구간 위쪽 끝은 "
            f"{upper * 100:.2f}%입니다 ({len(games):,}판 기준)."
        )
    lines += [
        "",
        f"명세의 안정성 조건은 가문마다 리그 예산 자체 대국 {REQUIRED_GAMES:,}판과, 외부 UCI 도구로 스톡피시와 둔 1,000판입니다. "
        f"이 리포트는 앞의 것만 다룹니다. 뒤의 것은 `tools/m2_stockfish_external.py`가 따로 리포트를 씁니다. "
        f"빌드가 바뀔 때마다 다시 돌리는 분량은 {REBUILD_GAMES}판입니다.",
        "",
        "## 엔진 오류",
        "",
    ]
    lines += measure.markdown_table(
        ["항목", "건수", "기준"],
        [
            ("불법수", errors["illegal_move"], 0),
            ("크래시", errors["crash"], 0),
            ("응답 없음", errors["no_response"], 0),
            ("알 수 없는 응답", errors["protocol"], 0),
            ("엔진이 스스로 알린 내부 오류 (`info string internal error`)", errors["internal_error"], 0),
            ("예산 부족패 (보고한 노드가 남은 예산을 넘음)", errors["budget"], 0),
            ("같은 시드로 다시 둔 판", errors["replayed_games"], 0),
            ("끝내지 못한 판 (심판 오류 등)", errors["failed_jobs"], 0),
        ],
    )
    lines += [
        "",
        "## 노드 장부 검사",
        "",
        f"- 검사한 수: {moves_checked:,}수 (그중 오프닝 지식으로 예산 없이 둔 수 {book_moves:,}수)",
        "- 검사 내용: 수마다 보고한 노드가 남은 예산 이하인지, 저장된 남은 예산이 "
        "`직전 남은 예산 − 사용 노드 + 추가분`과 같은지, 오프닝 지식 수가 0 노드로 보고됐는지"
        + (", 그리고 수당 허용량 `min(남은 예산, 남은 예산 ÷ k + 추가분)` 이하인지" if args.check_allowance else ""),
        f"- 불일치: {len(violations)}건",
    ]
    for text in violations[:20]:
        lines.append(f"  - `{text}`")
    if len(violations) > 20:
        lines.append(f"  - 그 밖에 {len(violations) - 20}건")
    lines += ["", "## 뽑힌 조건의 분포", ""]
    if mixed:
        lines += measure.markdown_table(["가문", "프로필 수"], sorted(family_counts.items()))
        lines += [""]
    lines += measure.markdown_table(
        ["각성 차수", "프로필 수"], [(f"{stage}차" if stage else "보통", count) for stage, count in sorted(stage_counts.items())]
    )
    lines += [""]
    lines += measure.markdown_table(["약점 (각성 프로필)", "프로필 수"], sorted(flaw_counts.items()) or [("-", 0)])
    lines += [""]
    lines += measure.markdown_table(["대회 배수", "판 수"], sorted((str(k), v) for k, v in tournaments.items()))
    lines += ["", f"아마겟돈 규칙으로 둔 판: {armageddon}판", "", "## 종료 사유", ""]
    lines += measure.markdown_table(["사유", "판 수"], list(measure.termination_counts(games).items()))
    lines += [""]
    if failures:
        lines += ["## 끝내지 못한 판", ""]
        for failure in failures[:10]:
            detail = (failure["detail"] or "").strip().splitlines()
            lines.append(f"- `{failure['job_id']}` ({failure['kind']}): {detail[-1] if detail else ''}")
        lines.append("")
    lines += measure.cost_lines(games)
    measure.write_report(ctx.report_path, lines)
    if passed:
        word = "PASS"
    elif clean:
        word = f"PARTIAL (clean, but the condition needs {REQUIRED_GAMES} games at league budget)"
    else:
        word = "FAIL"
    print(
        f"stability: {len(games)}/{len(jobs)} games, errors {error_total}, "
        f"bookkeeping violations {len(violations)}, failed {summary['failed']} -> {word}"
    )
    # 0: the condition is met; 3: clean but partial; 1: errors.
    return 0 if passed else (3 if clean else 1)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
