#!/usr/bin/env python3
"""Milestone 3 family distinctness (spec "가문 구별 검증").

--build fixes the positions: from the trial league games (tools/m3_league.py,
data/m3/league.sqlite) at most 4 positions per game are drawn with the seed,
all after 16 game moves (8 by each side: no player is still within its
opening knowledge). Positions with a single legal move are dropped, and so
are positions where the referee's best and second best move (one search
with 8B nodes, one with the best move left out through `go searchmoves`)
are 200 centipawns or more apart. 2,000 positions go to
data/m3/distinct-positions.json.

--run asks every family's standard player without noise (focus and mental
20) for its move in every position, at 0.5x, 1x and 2x its per-move budget
(B x exchange rate x factor): `ucinewgame`, `position fen <opening> moves
<game moves>`, `go nodes N`. For every pair of families the agreement of
the 1x players must be at most 70% and at least 10 points below the smaller
of the two families' own 0.5x-against-2x agreements.

--awakened adds the awakened test players (awakened2, awakened3) and the
perfect player of every family: an awakened player must agree most with
the perfect player of its own family.

The report also gives the planner's plan statistics from the source games
(plan persistence, plan changes, share of plan-fitting moves; see
tools/m3_plans.py).

    .venv/bin/python tools/m3_distinct.py --build --run --jobs 3
    .venv/bin/python tools/m3_distinct.py --run --awakened
    .venv/bin/python tools/m3_distinct.py --build --run --source <db> --positions 20 --families alphabeta,baseline \\
        --base-budget 300 --jobs 1 --allow-no-searchmoves --allow-stale-openings

Resumable (answers are kept in data/m3/distinct-*.jsonl). Writes
reports/m3-distinct.md.
"""

import concurrent.futures
import json
import multiprocessing
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "league"))

from cec import budget as budget_mod  # noqa: E402
from cec import distinct, elo, families, measure, profiles  # noqa: E402
from cec.config import ConfigError  # noqa: E402
from cec.game import _base_referee_profile  # noqa: E402
from cec.store import Store  # noqa: E402
from cec.uci import watch_parent  # noqa: E402

DEFAULT_MULTS = (500, 1000, 2000)
CHUNK = 100


# -- parallel helpers ---------------------------------------------------------------------


def ordered_results(func, tasks, workers, keep_going=lambda: True):
    """Runs func(task) in worker processes and yields the results in task
    order. Stops submitting when keep_going() turns false."""
    context = multiprocessing.get_context("spawn")
    window = max(1, 2 * workers)
    # watch_parent: the workers and their engines end when this process is killed.
    with concurrent.futures.ProcessPoolExecutor(max_workers=workers, mp_context=context, initializer=watch_parent) as pool:
        pending = []
        tasks = iter(tasks)
        exhausted = False
        while True:
            while not exhausted and len(pending) < window and keep_going():
                try:
                    task = next(tasks)
                except StopIteration:
                    exhausted = True
                    break
                pending.append(pool.submit(func, task))
            if not pending:
                break
            yield pending.pop(0).result()
        for future in pending:
            future.cancel()


def read_jsonl(path, header):
    """Lines of a cache file whose first line equals `header`."""
    out = []
    if not os.path.exists(path):
        return out
    with open(path, "r", encoding="utf-8") as handle:
        first = handle.readline()
        try:
            if json.loads(first) != header:
                return out
        except ValueError:
            return out
        for line in handle:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    break
    return out


def open_jsonl(path, header, items):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    handle = open(path, "w", encoding="utf-8", newline="\n")
    handle.write(json.dumps(header, sort_keys=True) + "\n")
    for item in items:
        handle.write(json.dumps(item, sort_keys=True) + "\n")
    handle.flush()
    return handle


# -- build ---------------------------------------------------------------------------------


def load_source_games(paths, prefix, pool=False):
    """Games of the source databases (the run whose name starts with
    `prefix`; several matching runs in one database are refused unless
    `pool`, see families.select_runs), as dicts with key, opening fen, the
    list of moves and the run name."""
    games = []
    for path in paths:
        if not os.path.exists(path):
            raise ConfigError(f"source database {path} not found (run tools/m3_league.py first)")
        tag = os.path.splitext(os.path.basename(path))[0]
        with Store(path, readonly=True) as store:
            runs = families.select_runs(store, prefix, pool, label=path)
            for game in store.games():
                if game["run_id"] not in runs:
                    continue
                run_name = runs[game["run_id"]]
                if game["prefix_moves"]:
                    continue
                moves = [m["move"] for m in store.moves(game["id"])]
                games.append(
                    {
                        "key": f"{tag}/{run_name}/{game['job_id']}",
                        "fen": game["opening_fen"],
                        "moves": moves,
                        "db": path,
                        "id": game["id"],
                        "run": run_name,
                    }
                )
    games.sort(key=lambda g: g["key"])
    return games


def build_task(task):
    """Worker: the accepted positions of one group of games."""
    config, profile, base_budget, nodes, settings, group = task
    prober = distinct.Prober(config, profile, base_budget, name="referee")
    out = []
    try:
        for game in group:
            accepted = []
            counts = {"tried": 0, "single": 0, "gap": 0}
            candidates = distinct.seeded_order(
                distinct.candidate_plies(len(game["moves"]), settings["min_history"]), settings["seed"], game["key"]
            )
            for ply in candidates[: settings["max_tries"]]:
                if len(accepted) >= settings["per_game"]:
                    break
                history = game["moves"][:ply]
                counts["tried"] += 1
                legal = prober.legal(game["fen"], history)
                if len(legal) <= 1:
                    counts["single"] += 1
                    continue
                if settings["gap_filter"]:
                    best, best_cp, second_cp = distinct.referee_gap(prober, game["fen"], history, nodes, legal)
                    if best_cp is None or second_cp is None or best_cp - second_cp >= settings["gap_cp"]:
                        counts["gap"] += 1
                        continue
                else:
                    outcome = prober.search(game["fen"], history, nodes)
                    best, best_cp, second_cp = outcome.bestmove, distinct.outcome_cp(outcome), None
                accepted.append(
                    {
                        "id": distinct.position_id(game["fen"], history),
                        "game": game["key"],
                        "fen": game["fen"],
                        "moves": history,
                        "history": ply,
                        "legal": len(legal),
                        "ref_best": best,
                        "ref_cp": best_cp,
                        "second_cp": second_cp,
                    }
                )
            out.append({"key": game["key"], "accepted": accepted, **counts})
    finally:
        prober.close()
    return out


def searchmoves_supported(config, profile, base_budget):
    """True when the engine honours `go searchmoves`."""
    prober = distinct.Prober(config, profile, base_budget, name="referee")
    try:
        prober.search("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1", [], 50, searchmoves=["a2a3"])
        return True
    except distinct.SearchmovesUnsupported:
        return False
    finally:
        prober.close()


def build(ctx, args):
    sources = [os.path.abspath(p) for p in (args.source or os.path.join(ctx.config.root, "data", "m3", "league.sqlite")).split(",")]
    games = load_source_games(sources, args.source_runs, args.pool_runs)
    if not games:
        raise ConfigError("the source databases hold no games")
    referee = profiles.referee_profile_for(_base_referee_profile(ctx.config), [])
    nodes = budget_mod.referee_budget(ctx.config, ctx.base_budget, [])
    gap_filter = searchmoves_supported(ctx.config, referee, ctx.base_budget)
    if not gap_filter and not args.allow_no_searchmoves:
        raise ConfigError(
            "the engine ignores `go searchmoves`, so the referee's second best move cannot be found; "
            "use a milestone 3 build, or --allow-no-searchmoves for a smoke test (no 2-pawn filter)"
        )
    settings = {
        "seed": ctx.run_seed,
        "per_game": args.per_game,
        "min_history": args.min_history,
        "gap_cp": args.gap_cp,
        "max_tries": 2 * args.per_game + 4,
        "gap_filter": gap_filter,
    }
    order = distinct.seeded_order([g["key"] for g in games], ctx.run_seed, "games")
    by_key = {g["key"]: g for g in games}
    ordered = [by_key[k] for k in order]
    header = {
        "kind": "distinct-build",
        "settings": settings,
        "nodes": nodes,
        "referee": profiles.profile_hash(referee),
        "engine": ctx.build["binary_sha256"],
        "sources": [g["key"] for g in ordered],
    }
    digest = profiles.profile_hash(header)[:10]
    cache_path = os.path.join(os.path.dirname(os.path.abspath(args.positions_file)), f"distinct-build-{digest}.jsonl")
    done = {item["key"]: item for item in read_jsonl(cache_path, header)}
    total = sum(len(item["accepted"]) for item in done.values())
    handle = open_jsonl(cache_path, header, done.values())
    try:
        groups = []
        group = []
        for game in ordered:
            if game["key"] in done:
                continue
            group.append(game)
            if len(group) >= 10:
                groups.append(group)
                group = []
        if group:
            groups.append(group)
        state = {"total": total}
        tasks = ((ctx.config, referee, ctx.base_budget, nodes, settings, g) for g in groups)
        started = time.monotonic()
        for result in ordered_results(build_task, tasks, ctx.jobs, lambda: state["total"] < args.positions):
            for item in result:
                done[item["key"]] = item
                handle.write(json.dumps(item, sort_keys=True) + "\n")
                state["total"] += len(item["accepted"])
            handle.flush()
            if not ctx.quiet:
                print(f"[distinct build] {state['total']} positions, {time.monotonic() - started:.0f}s", file=sys.stderr, flush=True)
    finally:
        handle.close()
    positions = []
    tried = single = gap = used_games = 0
    for game in ordered:
        item = done.get(game["key"])
        if item is None or len(positions) >= args.positions:
            continue
        used_games += 1
        tried += item["tried"]
        single += item["single"]
        gap += item["gap"]
        for position in item["accepted"]:
            if len(positions) < args.positions:
                positions.append(position)
    document = {
        "meta": {
            "count": len(positions),
            "wanted": args.positions,
            "games": used_games,
            "source_games": len(games),
            "sources": [measure.display_path(p, ctx.config.root) for p in sources],
            "source_runs": args.source_runs,
            "source_run_names": sorted({g["run"] for g in games}),
            "seed": ctx.run_seed,
            "per_game": args.per_game,
            "min_history": args.min_history,
            "gap_cp": args.gap_cp,
            "gap_filter": gap_filter,
            "referee_nodes": nodes,
            "base_budget": ctx.base_budget,
            "engine_binary": ctx.build["binary_sha256"],
            "engine_build": ctx.build["label"],
            "tried": tried,
            "dropped_single": single,
            "dropped_gap": gap,
            "date": ctx.date,
        },
        "positions": positions,
    }
    os.makedirs(os.path.dirname(os.path.abspath(args.positions_file)), exist_ok=True)
    with open(args.positions_file, "w", encoding="utf-8", newline="\n") as out:
        json.dump(document, out, indent=1, sort_keys=True)
        out.write("\n")
    print(f"{len(positions)} positions from {used_games} games written to {args.positions_file}")
    if len(positions) < args.positions:
        print(f"warning: only {len(positions)} of {args.positions} positions (too few source games)", file=sys.stderr)
    return document


# -- run -------------------------------------------------------------------------------------


def per_move_nodes(config, profile, base_budget, mult):
    """Per-move average budget of a player times mult/1000: the nodes the
    player gets for one position (exchange rate, calc and talent included)."""
    b = budget_mod.player_budget(profile, config, base_budget=base_budget, extra_permille=mult)
    moves = config.average_moves
    return max(1, (b["base"] + moves * b["inc"]) // moves)


def answer_task(task):
    """Worker: one player's moves in a chunk of positions."""
    config, profile, base_budget, seed, nodes, chunk = task
    prober = distinct.Prober(config, profile, base_budget, seed=seed, name=profile.get("name", "player"))
    answers = {}
    try:
        for position in chunk:
            outcome = prober.search(position["fen"], position["moves"], nodes)
            answers[position["id"]] = outcome.bestmove
    finally:
        prober.close()
    return answers


def players_for(ctx, names, mults, awakened):
    """{label: (profile, nodes)} of everybody asked."""
    out = {}
    for family in names:
        base = profiles.noise_free(ctx.family_profile(family, "standard"))
        for mult in mults:
            label = f"{family}-x{mult / 1000:g}"
            out[label] = (profiles.with_name(base, label), per_move_nodes(ctx.config, base, ctx.base_budget, mult))
        if awakened:
            for name in ("perfect", "awakened2", "awakened3"):
                profile = ctx.family_profile(family, name)
                out[f"{family}-{name}"] = (profile, per_move_nodes(ctx.config, profile, ctx.base_budget, 1000))
    return out


def collect_answers(ctx, args, positions_doc, players):
    positions = positions_doc["positions"]
    header = {
        "kind": "distinct-answers",
        "positions": profiles.profile_hash([p["id"] for p in positions]),
        "engine": ctx.build["binary_sha256"],
        "config": ctx.config.identity_hash(),
        "base_budget": ctx.base_budget,
        "seed": ctx.run_seed,
    }
    digest = profiles.profile_hash(header)[:10]
    cache_path = os.path.join(ctx.config.root, "data", "m3", f"distinct-answers-{digest}.jsonl") if args.answers is None else args.answers
    cached = read_jsonl(cache_path, header)
    answers = {label: {} for label in players}
    for item in cached:
        label = item["player"]
        if label in players and item["profile"] == profiles.profile_hash(players[label][0]) and item["nodes"] == players[label][1]:
            answers[label].update(item["answers"])
    handle = open_jsonl(cache_path, header, cached)
    tasks = []
    for label, (profile, nodes) in sorted(players.items()):
        missing = [p for p in positions if p["id"] not in answers[label]]
        for start in range(0, len(missing), CHUNK):
            tasks.append((label, (ctx.config, profile, ctx.base_budget, ctx.run_seed, nodes, missing[start : start + CHUNK])))
    started = time.monotonic()
    try:
        for (label, _), result in zip(tasks, ordered_results(answer_task, [t for _, t in tasks], ctx.jobs)):
            answers[label].update(result)
            profile, nodes = players[label]
            handle.write(json.dumps({"player": label, "profile": profiles.profile_hash(profile), "nodes": nodes,
                                     "answers": result}, sort_keys=True) + "\n")
            handle.flush()
            if not ctx.quiet:
                done = sum(len(a) for a in answers.values())
                print(f"[distinct run] {done}/{len(players) * len(positions)} answers, {time.monotonic() - started:.0f}s",
                      file=sys.stderr, flush=True)
    finally:
        handle.close()
    return answers, cache_path


def share_text(same, n):
    if not n:
        return "-"
    low, high = elo.wilson_interval(same, n)
    return f"{same / n * 100:.1f}% [{low * 100:.1f}, {high * 100:.1f}]"


def plan_lines(sources, run_names):
    """Planner plan statistics of the source games (report section): the
    runs the positions were built from (`run_names`) only."""
    sequences = []
    wanted = set(run_names)
    for path in sources:
        if not os.path.exists(path):
            continue
        with Store(path, readonly=True) as store:
            runs = {row["id"]: row["name"] for row in store.db.execute("SELECT id, name FROM runs")}
            for game in store.games():
                if runs.get(game["run_id"]) not in wanted:
                    continue
                sequences += families.plan_sequences(store, game)
    stats = families.plan_statistics(sequences)
    if not stats["moves_with_line"]:
        return ["원본 기보에 계획형 선수의 계획 줄이 없습니다(계획형이 없는 빌드이거나 시험 리그에 계획형이 없음).", ""]
    p = stats["persistence"]
    c = stats["censored"]
    lines = [
        f"- 계획형 쪽 {stats['sides']}판, 계획 줄이 있는 자기 수 {stats['moves_with_line']:,}수.",
        f"- 계획 유지 길이(자기 수): 끝난 구간 {p['count']}개, 평균 {measure.fmt_num(p['mean'], 2)}, 중앙값 {measure.fmt_num(p['median'], 1)}, "
        f"최대 {p['max'] if p['max'] is not None else '-'}; 판이 끝나 끊긴 구간 {c['count']}개, 평균 {measure.fmt_num(c['mean'], 2)}.",
        f"- 판당 계획 변경(planchange=1, 첫 계획 포함): {measure.fmt_num(stats['changes_per_side'], 2)}회.",
        f"- 계획에 맞는 수의 비율(오프닝 지식 수와 계획 없음 제외): **{measure.fmt_pct(stats['fit_ratio'])}**"
        + ("" if stats["fit_ci"][0] is None else f" [{stats['fit_ci'][0] * 100:.1f}%, {stats['fit_ci'][1] * 100:.1f}%]")
        + f" ({stats['fit_moves']:,}수, 대괄호는 판의 한쪽을 단위로 한 95% 구간).",
        "",
    ]
    lines += measure.markdown_table(
        ["계획", "쓰인 비율", "계획에 맞는 수의 비율"],
        [
            (
                f"{families.PLAN_KO.get(plan, plan)} (`{plan}`)",
                measure.fmt_pct(share),
                measure.fmt_pct(stats["fit_by_plan"].get(plan, (0, None))[1]),
            )
            for plan, share in stats["usage"].items()
        ],
    )
    return lines + [""]


def report(ctx, args, positions_doc, names, mults, players, answers, awakened):
    positions = [p["id"] for p in positions_doc["positions"]]
    meta = positions_doc["meta"]

    def share(a, b):
        return distinct.agreement(answers[a], answers[b], positions)

    one = 1000 if 1000 in mults else mults[len(mults) // 2]
    low_m, high_m = mults[0], mults[-1]

    def lab(family, m):
        return f"{family}-x{m / 1000:g}"

    self_agree = {f: share(lab(f, low_m), lab(f, high_m)) for f in names}
    rows = []
    verdicts = []
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            same, n = share(lab(a, one), lab(b, one))
            cross = same / n if n else None
            sa = self_agree[a][0] / self_agree[a][1] if self_agree[a][1] else None
            sb = self_agree[b][0] / self_agree[b][1] if self_agree[b][1] else None
            smaller = a if (sa is not None and sb is not None and sa <= sb) else b
            mean, lo, hi, _ = distinct.paired_difference(
                ((answers[lab(smaller, low_m)], answers[lab(smaller, high_m)])),
                ((answers[lab(a, one)], answers[lab(b, one)])),
                positions,
            )
            ok = distinct.pair_verdict(cross, sa, sb)
            verdicts.append(ok)
            rows.append(
                (
                    f"{a} 대 {b}",
                    share_text(same, n),
                    f"{min(sa, sb) * 100:.1f}% ({smaller})" if sa is not None and sb is not None else "-",
                    "-" if mean is None else f"{mean * 100:+.1f} [{(lo or 0) * 100:+.1f}, {(hi or 0) * 100:+.1f}]",
                    "-" if ok is None else ("통과" if ok else "기준 밖"),
                )
            )
    passed = sum(1 for v in verdicts if v)
    total_nodes = sum(nodes * len(positions) for _, nodes in players.values())
    ctx.expected_cpu_first = (len(positions) * len(players), total_nodes / measure.ESTIMATE_NPS)
    ctx.expected_cpu_unit = "번 탐색"
    lines = measure.header_lines(
        "마일스톤 3 가문 구별 리포트",
        ctx,
        meta.get("games", 0),
        extra=[
            ("포지션", f"{len(positions):,}개 (`{measure.display_path(args.positions_file, ctx.config.root)}`, 원본 기보 {meta.get('games', 0)}판에서 판마다 {meta.get('per_game')}개 이하, "
             f"기보 {meta.get('min_history')}수 이후). 위 \"판 수\"는 포지션을 뽑은 판의 수입니다"),
            ("뺀 포지션", f"합법수 하나 {meta.get('dropped_single', 0)}개, 심판 최선과 차선 {meta.get('gap_cp')}센티폰 이상 {meta.get('dropped_gap', 0)}개"
             + ("" if meta.get("gap_filter", True) else " **(엔진이 searchmoves를 지원하지 않아 차선 걸러내기를 하지 않음: 시험 실행 전용)**")),
            ("포지션을 만든 빌드", f"`{meta.get('engine_build', '?')}` (바이너리 SHA-256 `{str(meta.get('engine_binary', '?'))[:16]}`)"),
            ("원본 실행", ", ".join(f"`{r}`" for r in meta.get("source_run_names", [])) or "(기록 없음: 이전 형식의 포지션 파일)"),
            ("선수", "가문별 표준 선수, 집중력·멘탈 20(잡음 없음), 수당 평균 예산(B × 환율)의 "
             + ", ".join(f"{m / 1000:g}배" for m in mults) + "를 `go nodes`로"),
            ("가문", ", ".join(families.family_ko(n) for n in names)),
        ],
    )
    lines += [
        "## 결론",
        "",
        f"- 가문 쌍 {len(verdicts)}개 가운데 {passed}개가 통과했습니다. 기준: {one / 1000:g}배 선수끼리의 일치율이 70% 이하이고, "
        f"두 가문 각각의 {low_m / 1000:g}배 대 {high_m / 1000:g}배 일치율 가운데 작은 쪽보다 10%포인트 이상 낮음.",
        "- 대괄호는 95% 구간입니다(일치율은 윌슨 구간, 차는 같은 포지션끼리 짝지은 차의 정규 근사).",
        "",
        "## 가문 쌍",
        "",
    ]
    lines += measure.markdown_table(
        ["가문 쌍", f"{one / 1000:g}배끼리 일치율 [95% 구간]", f"자기 가문 {low_m / 1000:g}배 대 {high_m / 1000:g}배 (작은 쪽)",
         "차 (자기 − 가문 쌍, %포인트)", "판정"],
        rows,
    )
    lines += ["", "## 같은 가문의 예산 차이", ""]
    lines += measure.markdown_table(
        ["가문", f"{low_m / 1000:g}배 대 {high_m / 1000:g}배 일치율 [95% 구간]"]
        + [f"{m / 1000:g}배 대 {mm / 1000:g}배" for m, mm in zip(mults, mults[1:])],
        [
            [families.family_ko(f), share_text(*self_agree[f])]
            + [share_text(*share(lab(f, m), lab(f, mm))) for m, mm in zip(mults, mults[1:])]
            for f in names
        ],
    )
    lines += ["", f"## {one / 1000:g}배 선수의 일치율 표", ""]
    lines += measure.markdown_table(
        ["", *names],
        [
            [a] + ["-" if a == b else f"{share(lab(a, one), lab(b, one))[0] / max(1, share(lab(a, one), lab(b, one))[1]) * 100:.1f}%" for b in names]
            for a in names
        ],
    )
    awakened_ok = None
    if awakened:
        lines += ["", "## 각성 선수", ""]
        awakened_rows = []
        awakened_ok = True
        for family in names:
            for name in ("awakened2", "awakened3"):
                label = f"{family}-{name}"
                values = {g: share(label, f"{g}-perfect") for g in names}
                best = max(names, key=lambda g: (values[g][0] / values[g][1] if values[g][1] else -1, g == family))
                own = values[family]
                ok = best == family or (values[best][1] and own[1] and values[best][0] / values[best][1] <= own[0] / own[1])
                awakened_ok = awakened_ok and bool(ok)
                awakened_rows.append(
                    [label] + [share_text(*values[g]) for g in names] + ["통과" if ok else "기준 밖"]
                )
        lines += measure.markdown_table(["각성 선수", *[f"{g} 만점 선수" for g in names], "자기 가문이 가장 높음"], awakened_rows)
    lines += ["", "## 계획형 통계", ""]
    sources = [os.path.join(ctx.config.root, p) if not os.path.isabs(p) else p for p in meta.get("sources", [])]
    lines += plan_lines(sources, meta.get("source_run_names", []))
    lines += ["## 계산량", ""]
    lines += [f"- 선수 {len(players)}명 × 포지션 {len(positions):,}개, 선수 노드 합계 약 {total_nodes:,}", ""]
    measure.write_report(ctx.report_path, lines)
    print(f"distinct: {passed}/{len(verdicts)} family pairs pass" + ("" if awakened_ok is None else f", awakened {'OK' if awakened_ok else 'FAIL'}"))
    return 0 if passed == len(verdicts) and awakened_ok in (None, True) else 1


def main(argv=None):
    parser = measure.parser_for(__doc__.splitlines()[0], default_games=0)
    measure.add_families_argument(parser)
    parser.add_argument("--build", action="store_true", help="fix the positions from the trial league games")
    parser.add_argument("--run", action="store_true", help="ask the players and write the report")
    parser.add_argument("--awakened", action="store_true", help="also the awakened and perfect players")
    parser.add_argument("--source", default=None, help="source databases, comma-separated (default data/m3/league.sqlite)")
    parser.add_argument("--source-runs", default="league-",
                        help="the run whose name starts with this (one run per database unless --pool-runs)")
    parser.add_argument("--pool-runs", action="store_true",
                        help="pool every matching run of a database (smoke tests; mixes conditions)")
    parser.add_argument("--positions", type=int, default=2000)
    parser.add_argument("--per-game", type=int, default=distinct.PER_GAME)
    parser.add_argument("--min-history", type=int, default=distinct.MIN_HISTORY)
    parser.add_argument("--gap-cp", type=int, default=distinct.GAP_CP)
    parser.add_argument("--positions-file", default=None, help="default data/m3/distinct-positions.json")
    parser.add_argument("--answers", default=None, help="answer cache (default data/m3/distinct-answers-<digest>.jsonl)")
    parser.add_argument("--mults", default="0.5,1,2", help="budget factors of the standard players")
    parser.add_argument("--allow-no-searchmoves", action="store_true",
                        help="smoke test with a build without `go searchmoves` (no 2-pawn filter)")
    args = parser.parse_args(argv)
    if args.family:
        raise ConfigError("m3_distinct.py takes --families, not --family")
    if not (args.build or args.run or args.awakened):
        raise ConfigError("give --build, --run and/or --awakened")
    ctx = measure.Context(args, "distinct", milestone="m3", uses_openings=False)
    if args.positions_file is None:
        args.positions_file = os.path.join(ctx.config.root, "data", "m3", "distinct-positions.json")
    names = families.parse_families(args.families, ctx.config)
    mults = sorted({int(round(float(v) * 1000)) for v in args.mults.split(",") if v.strip()})
    if len(mults) < 2:
        raise ConfigError("--mults needs at least two factors")
    if args.build:
        document = build(ctx, args)
    else:
        try:
            with open(args.positions_file, "r", encoding="utf-8") as handle:
                document = json.load(handle)
        except (OSError, ValueError) as exc:
            raise ConfigError(f"cannot read {args.positions_file}: {exc} (run --build first)") from exc
    if not (args.run or args.awakened):
        return 0
    if not document["positions"]:
        raise ConfigError("no positions to ask")
    players = players_for(ctx, names, mults, args.awakened)
    answers, _ = collect_answers(ctx, args, document, players)
    return report(ctx, args, document, names, mults, players, answers, args.awakened)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
