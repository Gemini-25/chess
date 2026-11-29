#!/usr/bin/env python3
"""Reproducibility run of one family (milestone 2: alpha-beta; milestone 3: --family X).

The same games (random profiles, fixed seeds) are played four times:

    A  1 worker,   referee on demand
    B  N workers,  referee on demand      (the same games a second time)
    C  N workers,  referee on every move
    D  N workers,  referee off

A = B must be identical in every stored number (moves, scores, depth, nodes,
pv, budgets, results, referee numbers). C must have the same player data and
results as A (the referee only watches). D must make the same moves with the
same scores and nodes for as long as the game of A lasted (without a referee
nothing is adjudicated, so D games run on to a natural end).

    .venv/bin/python tools/m2_repro.py --games 100 --jobs 3

    .venv/bin/python tools/m2_repro.py --family planner --games 100 --jobs 3   (reports/m3-repro-planner.md)

Resumable. Writes reports/m2-repro.md (alpha-beta) or
reports/m3-repro-<family>.md. The "combined fingerprint" in the report can
be compared between Windows and Linux.
"""

import hashlib
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "league"))

from cec import measure, profiles  # noqa: E402
from cec.config import ConfigError  # noqa: E402
from cec.seeds import DetRng, derive_seed  # noqa: E402

PLAYER_COLUMNS = (
    "ply",
    "side",
    "move",
    "san",
    "fen",
    "white_cp",
    "black_cp",
    "score_cp",
    "score_mate",
    "depth",
    "nodes",
    "pv",
    "remaining",
    "book",
    "realnodes",
)
REFEREE_COLUMNS = ("ref_cp", "ref_mate", "ref_depth", "ref_nodes", "ref_best", "ref_pv", "loss_cp")
GAME_COLUMNS = ("result", "winner", "termination", "plies", "attempts", "white_nodes", "black_nodes")


def build_jobs(ctx, games, mode, talent_permille):
    family = ctx.family_name()
    jobs = []
    for index in range(games):
        rng = DetRng(derive_seed(ctx.run_seed, "repro-draw", index))
        white = profiles.random_profile(rng, f"random-{index:05d}-w", family, talent_permille)
        black = profiles.random_profile(rng, f"random-{index:05d}-b", family, talent_permille)
        opening = rng.choice(ctx.openings)
        jobs.append(
            {
                "job_id": f"repro/{index:05d}",
                "white": {"profile": white},
                "black": {"profile": black},
                "opening": {"fen": opening["fen"], "id": opening.get("id")},
                "seed": derive_seed(ctx.run_seed, "repro-game", index),
                "referee_mode": mode,
                "base_budget": ctx.base_budget,
            }
        )
    return jobs


def load_run(store, run_name):
    """{job_id: {"game": row, "moves": [rows]}} of a run."""
    run = store.get_run(run_name)
    out = {}
    if run is None:
        return out
    for game in store.games(run["id"]):
        out[game["job_id"]] = {"game": game, "moves": store.moves(game["id"])}
    return out


def rows_of(moves, columns):
    return [tuple(m[c] for c in columns) for m in moves]


def compare_full(a, b):
    """Differences between two runs that must be identical."""
    diffs = []
    for job_id in sorted(set(a) | set(b)):
        if job_id not in a or job_id not in b:
            diffs.append(f"{job_id}: missing in one run")
            continue
        ga, gb = a[job_id], b[job_id]
        for col in GAME_COLUMNS + ("fingerprint", "referee_fingerprint", "referee_calls", "referee_nodes_total"):
            if ga["game"][col] != gb["game"][col]:
                diffs.append(f"{job_id}: {col} {ga['game'][col]!r} != {gb['game'][col]!r}")
        if rows_of(ga["moves"], PLAYER_COLUMNS + REFEREE_COLUMNS) != rows_of(gb["moves"], PLAYER_COLUMNS + REFEREE_COLUMNS):
            diffs.append(f"{job_id}: move records differ")
    return diffs


def compare_players(a, b):
    """Differences in what the players did (referee numbers ignored)."""
    diffs = []
    for job_id in sorted(set(a) | set(b)):
        if job_id not in a or job_id not in b:
            diffs.append(f"{job_id}: missing in one run")
            continue
        ga, gb = a[job_id], b[job_id]
        for col in GAME_COLUMNS + ("fingerprint",):
            if ga["game"][col] != gb["game"][col]:
                diffs.append(f"{job_id}: {col} {ga['game'][col]!r} != {gb['game'][col]!r}")
        if rows_of(ga["moves"], PLAYER_COLUMNS) != rows_of(gb["moves"], PLAYER_COLUMNS):
            diffs.append(f"{job_id}: player records differ")
    return diffs


def compare_prefix(a, off):
    """The referee-off game must start with the moves of the adjudicated
    game (same scores and nodes); returns (differences, longer games)."""
    diffs = []
    longer = 0
    for job_id in sorted(set(a) | set(off)):
        if job_id not in a or job_id not in off:
            diffs.append(f"{job_id}: missing in one run")
            continue
        base = rows_of(a[job_id]["moves"], PLAYER_COLUMNS)
        free = rows_of(off[job_id]["moves"], PLAYER_COLUMNS)
        if len(free) < len(base):
            diffs.append(f"{job_id}: the referee-off game is shorter ({len(free)} < {len(base)} plies)")
        elif free[: len(base)] != base:
            first = next(i for i, (x, y) in enumerate(zip(base, free)) if x != y)
            diffs.append(f"{job_id}: players differ from ply {first + 1}")
        elif len(free) > len(base):
            longer += 1
        adjudicated = a[job_id]["game"]["termination"].startswith("adjudication")
        if not adjudicated and a[job_id]["game"]["fingerprint"] != off[job_id]["game"]["fingerprint"]:
            diffs.append(f"{job_id}: a game without adjudication differs")
    return diffs, longer


def combined_fingerprint(run):
    digest = hashlib.sha256()
    for job_id in sorted(run):
        digest.update(f"{job_id}:{run[job_id]['game']['fingerprint']}\n".encode("utf-8"))
    return digest.hexdigest()


def main(argv=None):
    parser = measure.parser_for(__doc__.splitlines()[0], default_games=100)
    parser.add_argument("--talent-permille", type=int, default=400, help="share of awakened profiles")
    args = parser.parse_args(argv)
    ctx = measure.Context(args, "repro")
    many = ctx.jobs
    # One set of runs per set of settings (see measure.Context.run_name).
    plans = [
        (ctx.run_name("repro-A-1worker-on_demand", args.talent_permille), "on_demand", 1),
        (ctx.run_name(f"repro-B-{many}workers-on_demand", args.talent_permille), "on_demand", many),
        (ctx.run_name(f"repro-C-{many}workers-every_move", args.talent_permille), "every_move", many),
        (ctx.run_name(f"repro-D-{many}workers-off", args.talent_permille), "off", many),
    ]
    for run_name, mode, workers in plans:
        ctx.jobs = workers
        ctx.run(build_jobs(ctx, args.games, mode, args.talent_permille), run_name)
    ctx.jobs = many

    wanted = {f"repro/{index:05d}" for index in range(args.games)}
    with ctx.store() as store:
        # Only the games asked for (the runs may hold more from a longer
        # earlier invocation with the same settings).
        runs = [
            {job_id: entry for job_id, entry in load_run(store, name).items() if job_id in wanted}
            for name, _, _ in plans
        ]
        all_games = [entry["game"] for run in runs for entry in run.values()]
        errors = {name: measure.error_summary(store, store.get_run(name)["id"]) for name, _, _ in plans}
    a, b, c, d = runs
    diff_ab = compare_full(a, b)
    diff_ac = compare_players(a, c)
    diff_ad, longer = compare_prefix(a, d)
    complete = all(len(run) == args.games for run in runs)
    error_total = sum(sum(e[k] for k in measure.ERROR_KINDS) + e["failed_jobs"] for e in errors.values())
    passed = complete and not diff_ab and not diff_ac and not diff_ad and error_total == 0
    moves_total = sum(len(entry["moves"]) for entry in a.values())
    adjudicated = sum(1 for entry in a.values() if entry["game"]["termination"].startswith("adjudication"))

    lines = measure.header_lines(
        measure.tool_title(ctx, "마일스톤 2 재현성 리포트", "재현성 리포트"),
        ctx,
        len(all_games),
        extra=[("가문", ctx.family_name()), ("각성 프로필 비율", f"{args.talent_permille / 10:.0f}%")],
    )
    lines += [
        "## 결론",
        "",
        ("**통과.** " if passed else "**실패.** ")
        + f"같은 {args.games}판을 네 가지 방식으로 두어 비교했습니다. "
        f"불일치는 두 번 돌리기 {len(diff_ab)}건, 매 수 심판 {len(diff_ac)}건, 심판 끔 {len(diff_ad)}건이고, "
        f"엔진 오류와 끝내지 못한 판은 합쳐서 {error_total}건입니다.",
        "",
        "## 비교 결과",
        "",
    ]
    lines += measure.markdown_table(
        ["비교", "같아야 하는 것", "판 수", "불일치"],
        [
            (
                f"A(동시 1판) 대 B(동시 {many}판), 심판은 필요할 때만",
                "수, 선수 평가값, 깊이, 노드, 수순, 남은 예산, 결과, 심판 값 전부",
                f"{len(a)} / {len(b)}",
                len(diff_ab),
            ),
            (
                "A 대 C(매 수 심판)",
                "수, 선수 평가값, 깊이, 노드, 수순, 남은 예산, 결과",
                f"{len(a)} / {len(c)}",
                len(diff_ac),
            ),
            (
                "A 대 D(심판 끔)",
                "A가 끝난 수까지의 수, 선수 평가값, 깊이, 노드, 수순, 남은 예산",
                f"{len(a)} / {len(d)}",
                len(diff_ad),
            ),
        ],
    )
    lines += [
        "",
        f"- 비교한 수: A 기준 {moves_total:,}수",
        f"- A에서 판정(기권·무승부)으로 끝난 판: {adjudicated}판. 심판을 끄면 판정이 없으므로 D는 {longer}판이 더 길게 이어졌고, "
        "그 판들은 A가 끝난 수까지만 비교했습니다.",
        f"- 전체 지문(A): `{combined_fingerprint(a)}`",
        "  - 이 값은 판마다의 수·평가값·노드·결과를 모두 묶은 해시입니다. 윈도우와 리눅스에서 같은 명령으로 돌려 이 값이 같으면 두 환경의 기보가 같습니다.",
        "",
    ]
    for title, diffs in (("A 대 B", diff_ab), ("A 대 C", diff_ac), ("A 대 D", diff_ad)):
        if diffs:
            lines += [f"### 불일치 내역: {title}", ""]
            lines += [f"- `{text}`" for text in diffs[:20]]
            if len(diffs) > 20:
                lines.append(f"- 그 밖에 {len(diffs) - 20}건")
            lines.append("")
    lines += ["## 실행별 오류", ""]
    lines += measure.markdown_table(
        ["실행", "판 수", "엔진 오류", "다시 둔 판", "끝내지 못한 판"],
        [
            (
                name,
                len(run),
                sum(errors[name][k] for k in measure.ERROR_KINDS),
                errors[name]["replayed_games"],
                errors[name]["failed_jobs"],
            )
            for (name, _, _), run in zip(plans, runs)
        ],
    )
    lines += [""]
    lines += measure.cost_lines(all_games)
    measure.write_report(ctx.report_path, lines)
    print(
        f"repro: A=B diffs {len(diff_ab)}, A=C diffs {len(diff_ac)}, A~D diffs {len(diff_ad)}, "
        f"errors {error_total} -> " + ("PASS" if passed else "FAIL")
    )
    return 0 if passed else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
