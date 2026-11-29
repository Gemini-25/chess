#!/usr/bin/env python3
"""Milestone 2 referee verification.

Part 1: the referee plays the perfect player (all abilities 20). The referee
moves with its per-position budget on fixed nodes, the perfect player on its
normal node clock. The referee must score at least 76%. Following the spec's
measurement rule the match is doubled while the 95% interval of the score
straddles 76%, up to 1,600 games and up to two games per opening.

Part 2: a sample of adjudicated games (resignations and draws) is taken
from existing databases and each is played on from the adjudication point
by referee against referee, without adjudication, to its natural end. Both
sides use the referee profile and the referee budget of the adjudicated
game itself (family pack included). The same game stored by several runs is
taken once. The criterion is counted on 500 resignations and 200 draws
(allowed: 5 and 10 flips); with fewer distinct games the check is reported
as incomplete, never as passed.

    .venv/bin/python tools/m2_referee.py --games 200 --jobs 3
    .venv/bin/python tools/m2_referee.py --sources data/m2/sensitivity.sqlite,data/m2/band.sqlite

    .venv/bin/python tools/m2_referee.py --family knowledge --games 200 --skip-flips   (milestone 3: the
        alpha-beta referee against the perfect player of another family; reports/m3-referee-knowledge.md)

--family changes the perfect player only; the referee is always the
alpha-beta referee profile. Resumable. Writes reports/m2-referee.md.
"""

import glob
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "league"))

from cec import budget as budget_mod  # noqa: E402
from cec import elo, measure, profiles  # noqa: E402
from cec.config import ConfigError  # noqa: E402
from cec.game import _base_referee_profile  # noqa: E402
from cec.seeds import DetRng, derive_seed  # noqa: E402
from cec.store import Store  # noqa: E402

RUN_MATCH = "referee-match"
RUN_FLIP = "referee-flips"
MATCH = "referee/vs-perfect"
PASS_SCORE = 0.76
RESIGN_ALLOWED = (5, 500)
DRAW_ALLOWED = (10, 200)


def referee_player(ctx, nodes, profile=None):
    """The referee as a player: fixed nodes per move, no clock. `profile`
    is the referee profile of an adjudicated game (default: the plain
    referee of the configuration)."""
    if profile is None:
        profile = profiles.referee_profile_for(_base_referee_profile(ctx.config), [])
    return {"profile": profile, "name": "referee", "clock": "fixed_nodes", "nodes_per_move": int(nodes)}


def collect_adjudicated(paths, own_db, engine_binary=None):
    """Adjudicated games of the source databases as dicts.

    One game is taken once, however many runs or databases hold it: two
    records are the same game when they start from the same position, were
    adjudicated the same way and consist of the same moves (a reproducibility
    database stores every game three times by design). Games of another
    engine binary are left out when `engine_binary` is given. Returns
    (games, number of duplicates left out, number of other-binary games).
    """
    found = {}
    duplicates = 0
    foreign = 0
    for path in paths:
        if not os.path.exists(path):
            continue
        with Store(path, readonly=True) as store:
            tag = os.path.splitext(os.path.basename(path))[0]
            runs = {row["id"]: row["name"] for row in store.db.execute("SELECT id, name FROM runs")}
            rows = store.games(None, "termination IN ('adjudication_resign', 'adjudication_draw')")
            for game in rows:
                run_name = runs.get(game["run_id"], "?")
                if run_name.startswith(RUN_FLIP):
                    continue
                if engine_binary is not None and game["engine_binary"] != engine_binary:
                    foreign += 1
                    continue
                moves = (game["prefix_moves"] or "").split() + [m["move"] for m in store.moves(game["id"])]
                identity = profiles.profile_hash(
                    [game["opening_fen"], moves, game["termination"], game["result"], game["referee_nodes"]]
                )
                if identity in found:
                    duplicates += 1
                    continue
                referee = store.get_profile(game["referee_hash"]) if game["referee_hash"] else None
                found[identity] = {
                    "key": f"{tag}/{run_name}/{game['job_id']}",
                    "identity": identity,
                    "termination": game["termination"],
                    "result": game["result"],
                    "opening_fen": game["opening_fen"],
                    "moves": moves,
                    "referee_nodes": game["referee_nodes"],
                    "referee_profile": referee,
                    "base_budget": game["base_budget"],
                    "armageddon": bool(game["armageddon"]),
                }
    games = sorted(found.values(), key=lambda item: (item["key"], item["identity"]))
    return games, duplicates, foreign


def sample(items, count, seed, label):
    pool = list(items)
    DetRng(derive_seed(seed, "referee-sample", label)).shuffle(pool)
    return sorted(pool[:count], key=lambda item: item["key"])


def flip_jobs(ctx, picked):
    jobs = []
    for item in picked:
        nodes = item["referee_nodes"] or budget_mod.referee_budget(ctx.config, item["base_budget"], [])
        # The referee that adjudicated the game plays it on: same profile
        # (family pack included), same nodes per position.
        player = referee_player(ctx, nodes, item.get("referee_profile"))
        jobs.append(
            {
                "job_id": "flip/" + item["identity"][:16],
                "white": player,
                "black": player,
                "opening": {"fen": item["opening_fen"]},
                "prefix_moves": item["moves"],
                "seed": derive_seed(ctx.run_seed, "referee-flip", item["key"]),
                "referee_mode": "off",
                "base_budget": item["base_budget"],
                "meta": {
                    "source": item["key"],
                    "adjudicated": item["termination"],
                    "adjudicated_result": item["result"],
                },
            }
        )
    return jobs


def main(argv=None):
    parser = measure.parser_for(__doc__.splitlines()[0], default_games=200)
    parser.add_argument("--sources", default=None, help="databases to sample adjudicated games from (default: data/<milestone>/*.sqlite)")
    parser.add_argument("--resign-sample", type=int, default=500)
    parser.add_argument("--draw-sample", type=int, default=200)
    parser.add_argument("--max-games", type=int, default=measure.MAX_MATCH_GAMES, help="upper limit when the match is extended")
    parser.add_argument("--any-build", action="store_true", help="also sample adjudicated games of other engine binaries")
    parser.add_argument("--skip-match", action="store_true", help="only replay adjudicated games")
    parser.add_argument("--skip-flips", action="store_true", help="only play referee against the perfect player")
    args = parser.parse_args(argv)
    ctx = measure.Context(args, "referee")
    perfect = ctx.profile("perfect")
    perfect_budget = budget_mod.player_budget(perfect, ctx.config)
    referee_nodes = budget_mod.referee_budget(ctx.config, ctx.base_budget, [perfect_budget["average"]])

    # One run per set of settings (see measure.Context.run_name).
    run_match = ctx.run_name(RUN_MATCH)
    run_flip = ctx.run_name(RUN_FLIP)

    # -- part 1: referee against the perfect player ---------------------------
    match_stats = None
    match_games = []
    match_errors = None
    planned = args.games
    if not args.skip_match:
        while True:
            jobs = measure.pair_jobs(
                MATCH,
                referee_player(ctx, referee_nodes),
                measure.as_player(perfect),
                planned,
                ctx.openings,
                ctx.run_seed,
                base_budget=ctx.base_budget,
                referee_mode="on_demand",
            )
            ctx.run(jobs, run_match)
            with ctx.store() as store:
                run_id = store.get_run(run_match)["id"]
                match_games = [g for g in measure.match_games(store, run_id, MATCH) if g["meta"]["pair"] < planned // 2]
                match_stats = elo.match_stats(measure.match_clusters(match_games))
                match_errors = measure.error_summary(store, run_id)
            if match_stats["games"] < planned:
                break
            # The spec's extension rule on the 76% line.
            more = measure.extended_games(
                planned, match_stats["score_lo"], match_stats["score_hi"], (PASS_SCORE,), ctx.openings, args.max_games
            )
            if more is None:
                break
            planned = more

    # -- part 2: adjudicated games played on by referee against referee ---------
    flips = None
    flip_games = []
    if not args.skip_flips:
        if args.sources:
            paths = [p.strip() for p in args.sources.split(",") if p.strip()]
        else:
            paths = sorted(glob.glob(os.path.join(ctx.config.root, "data", ctx.milestone, "*.sqlite")))
        if ctx.db_path not in paths and os.path.exists(ctx.db_path):
            paths.append(ctx.db_path)
        adjudicated, duplicates, foreign = collect_adjudicated(
            paths, ctx.db_path, None if args.any_build else ctx.build["binary_sha256"]
        )
        resigns = [a for a in adjudicated if a["termination"] == "adjudication_resign" and not a["armageddon"]]
        draws = [a for a in adjudicated if a["termination"] == "adjudication_draw" and not a["armageddon"]]
        picked = sample(resigns, args.resign_sample, ctx.run_seed, "resign") + sample(
            draws, args.draw_sample, ctx.run_seed, "draw"
        )
        jobs = flip_jobs(ctx, picked)
        if jobs:
            ctx.run(jobs, run_flip)
        flips = {
            "resign": {"available": len(resigns), "played": 0, "flipped": 0, "cap": 0, "examples": []},
            "draw": {"available": len(draws), "played": 0, "flipped": 0, "cap": 0, "examples": []},
            "sources": paths,
            "duplicates": duplicates,
            "foreign": foreign,
        }
        wanted = {job["job_id"] for job in jobs}
        if jobs:
            with ctx.store() as store:
                run_id = store.get_run(run_flip)["id"]
                for game in store.games(run_id):
                    if game["job_id"] not in wanted:
                        continue
                    flip_games.append(game)
                    meta = json.loads(game["meta_json"] or "{}")
                    kind = "resign" if meta.get("adjudicated") == "adjudication_resign" else "draw"
                    bucket = flips[kind]
                    bucket["played"] += 1
                    if game["termination"] == "move_cap":
                        bucket["cap"] += 1
                    if game["result"] != meta.get("adjudicated_result"):
                        bucket["flipped"] += 1
                        if len(bucket["examples"]) < 10:
                            bucket["examples"].append(
                                f"{meta.get('source')}: 판정 {meta.get('adjudicated_result')}, "
                                f"끝까지 두면 {game['result']} ({game['termination']}, {game['plies']}수)"
                            )

    # -- report ------------------------------------------------------------------
    lines = measure.header_lines(
        measure.tool_title(ctx, "마일스톤 2 심판 검증 리포트", "만점 선수 상대 심판 검증 리포트"),
        ctx,
        len(match_games) + len(flip_games),
        extra=[
            ("심판 프로필", f"가문 {profiles.family_of(_base_referee_profile(ctx.config))}, 능력치 모두 20, 성향과 잡음 없음"),
            ("심판 예산", f"포지션마다 {referee_nodes:,} 노드 (8B와 만점 선수 수당 평균 예산의 4배 중 큰 값)"),
        ],
    )
    lines += ["## 결론", ""]
    verdicts = []
    if match_stats is not None and match_stats["games"]:
        straddling = measure.extension_verdict(
            planned, match_stats["score_lo"], match_stats["score_hi"], (PASS_SCORE,), ctx.openings, args.max_games
        )
        undecided = bool(straddling) and planned < args.max_games
        ok = match_stats["score"] >= PASS_SCORE and not undecided
        verdicts.append(ok)
        if undecided:
            word = f"판정 보류 ({straddling})"
        else:
            word = ("통과" if ok else "미달") + (f" ({straddling}, 그 값으로 판정)" if straddling else "")
        lines.append(
            f"- 심판 대 만점 선수: 승점 **{match_stats['score'] * 100:.1f}%** ({match_stats['games']}판, "
            + (
                f"95% 구간 {match_stats['score_lo'] * 100:.1f}~{min(1.0, match_stats['score_hi']) * 100:.1f}%, "
                if match_stats["score_lo"] is not None
                else ""
            )
            + f"Elo 차 {elo.format_elo(match_stats)}). 기준 76% 이상: {word}."
        )
    if flips is not None:
        for kind, label, (allowed, per) in (("resign", "기권 판정", RESIGN_ALLOWED), ("draw", "무승부 판정", DRAW_ALLOWED)):
            bucket = flips[kind]
            if bucket["played"] >= per:
                ok = bucket["flipped"] <= allowed
                verdicts.append(ok)
                lo, hi = elo.wilson_interval(bucket["flipped"], bucket["played"])
                lines.append(
                    f"- {label} {bucket['played']}건을 심판끼리 끝까지 두었더니 결과가 달라진 판은 **{bucket['flipped']}건**입니다 "
                    f"(비율 {bucket['flipped'] / bucket['played'] * 100:.1f}%, 95% 구간 {lo * 100:.1f}~{hi * 100:.1f}%). "
                    f"기준 {per}건 중 {allowed}건 이하: {'통과' if ok else '초과'}."
                )
            elif bucket["played"]:
                # Too few distinct games: the criterion cannot be judged.
                # More flips than the whole criterion allows is a failure
                # all the same.
                failed = bucket["flipped"] > allowed
                verdicts.append(False)
                lo, hi = elo.wilson_interval(bucket["flipped"], bucket["played"])
                lines.append(
                    f"- {label}: **표본 부족.** 기준은 {per}건인데 서로 다른 판이 {bucket['played']}건뿐입니다 "
                    f"(가져올 수 있는 판 {bucket['available']}건). 그중 결과가 달라진 판은 {bucket['flipped']}건입니다 "
                    f"(비율 {bucket['flipped'] / bucket['played'] * 100:.1f}%, 95% 구간 {lo * 100:.1f}~{hi * 100:.1f}%). "
                    + (
                        f"이미 허용치 {allowed}건을 넘었으므로 **초과**입니다."
                        if failed
                        else f"{per}건을 채우기 전에는 **판정하지 않습니다**."
                    )
                )
            else:
                verdicts.append(False)
                lines.append(
                    f"- {label}: **표본 없음.** 기준은 {per}건인데 표본으로 쓸 판이 없습니다 "
                    f"(가져올 수 있는 판 {bucket['available']}건). 판정하지 않습니다."
                )
    lines.append("")

    if match_stats is not None:
        lines += ["## 심판 대 만점 선수", ""]
        lines += measure.markdown_table(
            ["판 수", "승무패 (심판 기준)", "승점", "무승부율", "Elo 차 [95% 구간]"],
            [
                (
                    match_stats["games"],
                    f"+{match_stats['wins']} ={match_stats['draws']} -{match_stats['losses']}",
                    measure.fmt_pct(match_stats["score"]),
                    measure.fmt_pct(match_stats["draw_rate"]),
                    elo.format_elo(match_stats),
                )
            ],
        )
        lines += [
            "",
            f"- 심판은 수마다 고정 {referee_nodes:,} 노드로 두고, 만점 선수는 한 판 예산 "
            f"{perfect_budget['base']:,} + 수당 {perfect_budget['inc']:,} 노드(수당 평균 {perfect_budget['average']:,})로 둡니다.",
            "- 판정은 리그와 같고, 판정용 심판은 선수 쪽 조건이 맞은 수에서만 불렀습니다.",
        ]
        if match_errors is not None:
            lines.append(
                f"- 엔진 오류: 불법수 {match_errors['illegal_move']}건, 크래시 {match_errors['crash']}건, "
                f"응답 없음 {match_errors['no_response']}건, 끝내지 못한 판 {match_errors['failed_jobs']}건"
            )
        lines += ["", "종료 사유:", ""]
        lines += measure.markdown_table(["사유", "판 수"], list(measure.termination_counts(match_games).items()) or [("-", 0)])
        lines.append("")

    if flips is not None:
        lines += ["## 판정 뒤집힘 검사", ""]
        lines += measure.markdown_table(
            ["판정", "가져올 수 있는 판", "다시 둔 판", "결과가 달라진 판", "500수 상한까지 간 판"],
            [
                ("기권", flips["resign"]["available"], flips["resign"]["played"], flips["resign"]["flipped"], flips["resign"]["cap"]),
                ("무승부", flips["draw"]["available"], flips["draw"]["played"], flips["draw"]["flipped"], flips["draw"]["cap"]),
            ],
        )
        lines += [
            "",
            "- 판정이 난 시점까지의 수순을 그대로 두고, 그 뒤를 심판 프로필 둘이 판정 없이 끝까지 둡니다. "
            "두 쪽 모두 그 판을 판정한 심판의 프로필(가문 팩 포함)과 심판 예산을 수마다 고정 노드로 씁니다.",
            f"- 여러 실행에 똑같이 저장된 판은 한 번만 셉니다 (겹쳐서 뺀 기록 {flips['duplicates']}건). "
            + (
                "엔진 빌드를 가리지 않고 모았습니다."
                if args.any_build
                else f"지금 엔진 바이너리로 둔 판만 모았습니다 (다른 빌드라서 뺀 기록 {flips['foreign']}건)."
            ),
            "- 표본은 아래 데이터베이스에서 실행 시드로 뽑았습니다: "
            + ", ".join(f"`{measure.display_path(p, ctx.config.root)}`" for p in flips["sources"]),
        ]
        for kind, label in (("resign", "기권"), ("draw", "무승부")):
            if flips[kind]["examples"]:
                lines += ["", f"결과가 달라진 {label} 판정:", ""]
                lines += [f"- {text}" for text in flips[kind]["examples"]]
        lines.append("")
    lines += measure.cost_lines(match_games + flip_games)
    measure.write_report(ctx.report_path, lines)
    if match_stats is not None and match_stats["games"]:
        print(f"referee v perfect: {match_stats['score'] * 100:.1f}% over {match_stats['games']} games")
    if flips is not None:
        print(
            f"flips: resign {flips['resign']['flipped']}/{flips['resign']['played']}, "
            f"draw {flips['draw']['flipped']}/{flips['draw']['played']}"
        )
    return 0 if all(verdicts) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
