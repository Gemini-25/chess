#!/usr/bin/env python3
"""Stability, second half: games against Stockfish driven by an external UCI
tool (every family, --family).

The spec's stability condition has two halves per family: 5,000 self-play
games with the project's own runner (tools/m2_stability.py) and 1,000 games
against Stockfish "with an external UCI tool". The point of the second half
is that the engine is driven by somebody else's UCI implementation: other
command sequences, real time controls, and a legality check that does not
come from our own code.

The external tool used here is python-chess (`chess.engine`), an independent
UCI driver with its own move generator. python-chess is a development aid
only (it is not needed to run the league) and no other UCI match tool is
installed on the development machine; cutechess-cli or fastchess can be used
the same way where they are available.

Every game draws, from its index and the run seed:

* a profile of the family from the whole range (abilities, personality,
  awakening stage with flaw and pack level), as in the self-play run;
* an opening of the opening set and the colour of the CEC engine;
* how the CEC engine is limited, which rotates through everything the spec
  wants an external tool to be able to use: fixed nodes, fixed depth, a
  fixed time per move, and a real clock with increment;
* a Stockfish strength (UCI_Elo ladder of the configuration, or full
  strength), limited by nodes.

A game ends by the rules (python-chess decides, draw claims included) or at
the move cap. Counted as errors of the CEC engine: an illegal or unparsable
move, the death of the process, no answer within the watchdog, and an
`info string internal error` line. The run passes with 1,000 games and no
error.

    .venv/bin/python tools/m2_stockfish_external.py --jobs 2            (1,000 games)
    .venv/bin/python tools/m2_stockfish_external.py --games 40 --jobs 2  (a partial run)

    .venv/bin/python tools/m2_stockfish_external.py --family mcts --jobs 2   (reports/m3-stockfish-external-mcts.md)

Resumable: finished games are kept in data/<milestone>/stockfish-external-<digest>.jsonl
and skipped. Writes reports/m2-stockfish-external.md (alpha-beta) or
reports/m3-stockfish-external-<family>.md.
"""

import argparse
import asyncio
import concurrent.futures
import json
import logging
import multiprocessing
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "league"))

from cec import families, measure, profiles  # noqa: E402
from cec.build import engine_build_info  # noqa: E402
from cec.config import Config, ConfigError  # noqa: E402
from cec.openings import STARTPOS_OPENING, load_set  # noqa: E402
from cec.seeds import DetRng, derive_seed  # noqa: E402

REQUIRED_GAMES = 1000
MODES = ("nodes", "depth", "movetime", "clock")
MODE_KO = {
    "nodes": "수당 고정 노드 (`go nodes`)",
    "depth": "고정 깊이 (`go depth`)",
    "movetime": "수당 고정 시간 (`go movetime`)",
    "clock": "실제 시계와 추가 시간 (`go wtime ...`)",
}
ERROR_KO = {
    "illegal_move": "불법수 또는 읽을 수 없는 수",
    "crash": "크래시 (프로세스 종료)",
    "no_response": "응답 없음 (감시 시간 초과)",
    "internal_error": "엔진이 스스로 알린 내부 오류",
    "setup": "설정을 받아들이지 않음",
}


def plan_game(index, seed, family, openings, ladder, base_budget, talent_permille):
    """Everything about game `index` that is drawn from the seed."""
    rng = DetRng(derive_seed(seed, "stockfish-external", index))
    profile = profiles.random_profile(rng, f"random-{index:05d}", family, talent_permille)
    opening = rng.choice(openings)
    mode = MODES[index % len(MODES)]
    rung = rng.choice(list(ladder) + [None])
    return {
        "index": index,
        "profile": profile,
        "opening": opening["fen"],
        "opening_id": opening.get("id"),
        "cec_white": bool(rng.below(2)),
        "mode": mode,
        # CEC limits: nodes around B, depth 4..7, 20..80 ms per move, or a
        # clock of 1..3 s with 10..30 ms increment.
        "nodes": rng.choice([base_budget // 4, base_budget, 2 * base_budget]),
        "depth": rng.randint(4, 7),
        "movetime_ms": rng.choice([20, 40, 80]),
        "clock_s": rng.choice([1.0, 2.0, 3.0]),
        "inc_s": rng.choice([0.01, 0.02, 0.03]),
        "stockfish_elo": rung,
        "game_seed": derive_seed(seed, "stockfish-external-seed", index),
    }


def play_one(plan, settings):
    """Plays one game through python-chess. Never raises: returns a record."""
    import chess
    import chess.engine

    record = {
        "index": plan["index"],
        "mode": plan["mode"],
        "cec_white": plan["cec_white"],
        "stockfish_elo": plan["stockfish_elo"],
        "stage": profiles.talent_stage(plan["profile"]),
        "errors": [],
        "result": "*",
        "termination": "unfinished",
        "plies": 0,
        "cec_moves": 0,
        "cec_nodes": 0,
    }
    started = time.monotonic()
    cec = None
    sf = None

    def fail(kind, detail):
        record["errors"].append({"kind": kind, "ply": record["plies"] + 1, "detail": str(detail)[:300]})

    # python-chess keeps only the last `info string` of a search, so the
    # engine's own error reports are picked up from its protocol log.
    internal = []

    class _Watch(logging.Handler):
        def emit(self, log_record):
            text = log_record.getMessage()
            if "info string internal error" in text:
                internal.append(text[-200:])

    watch = _Watch(level=logging.DEBUG)
    engine_log = logging.getLogger("chess.engine")
    engine_log.addHandler(watch)
    previous_level = engine_log.level
    engine_log.setLevel(logging.DEBUG)
    engine_log.propagate = False

    try:
        try:
            cec = chess.engine.SimpleEngine.popen_uci([settings["engine"]], timeout=settings["watchdog_s"])
            cec.configure(
                {
                    "Hash": settings["hash_mb"],
                    "BaseBudget": settings["base_budget"],
                    "Seed": str(plan["game_seed"]),
                    "Profile": profiles.canonical_json(plan["profile"]),
                }
            )
        except (chess.engine.EngineError, asyncio.TimeoutError, OSError) as exc:
            fail("setup", f"{type(exc).__name__}: {exc}")
            record["termination"] = "setup"
            return record
        sf = chess.engine.SimpleEngine.popen_uci([settings["stockfish"]], timeout=settings["watchdog_s"])
        options = {"Threads": 1, "Hash": 16}
        if plan["stockfish_elo"] is not None:
            options["UCI_LimitStrength"] = True
            options["UCI_Elo"] = plan["stockfish_elo"]
        sf.configure(options)

        board = chess.Board(plan["opening"])
        cec_colour = chess.WHITE if plan["cec_white"] else chess.BLACK
        clocks = {chess.WHITE: plan["clock_s"], chess.BLACK: plan["clock_s"]}
        game_token = object()
        sf_limit = chess.engine.Limit(nodes=settings["stockfish_nodes"])
        while True:
            outcome = board.outcome(claim_draw=True)
            if outcome is not None:
                record["result"] = outcome.result()
                record["termination"] = outcome.termination.name.lower()
                break
            if len(board.move_stack) >= settings["max_plies"]:
                record["result"] = "1/2-1/2"
                record["termination"] = "move_cap"
                break
            if board.turn == cec_colour:
                if plan["mode"] == "nodes":
                    limit = chess.engine.Limit(nodes=plan["nodes"])
                elif plan["mode"] == "depth":
                    limit = chess.engine.Limit(depth=plan["depth"])
                elif plan["mode"] == "movetime":
                    limit = chess.engine.Limit(time=plan["movetime_ms"] / 1000.0)
                else:
                    limit = chess.engine.Limit(
                        white_clock=max(0.05, clocks[chess.WHITE]),
                        black_clock=max(0.05, clocks[chess.BLACK]),
                        white_inc=plan["inc_s"],
                        black_inc=plan["inc_s"],
                    )
                clock_before = time.monotonic()
                try:
                    played = cec.play(board, limit, game=game_token, info=chess.engine.INFO_ALL)
                except chess.engine.EngineTerminatedError as exc:
                    fail("crash", exc)
                    record["termination"] = "crash"
                    break
                except chess.engine.EngineError as exc:
                    # python-chess could not use the answer: an illegal or
                    # unparsable move.
                    fail("illegal_move", exc)
                    record["termination"] = "illegal_move"
                    break
                except asyncio.TimeoutError:
                    fail("no_response", f"no bestmove within {settings['watchdog_s']} s")
                    record["termination"] = "no_response"
                    break
                spent = time.monotonic() - clock_before
                clocks[cec_colour] = clocks[cec_colour] - spent + plan["inc_s"]
                while internal:
                    fail("internal_error", internal.pop(0))
                if played.move is None or played.move not in board.legal_moves:
                    fail("illegal_move", f"bestmove {played.move}")
                    record["termination"] = "illegal_move"
                    break
                record["cec_moves"] += 1
                record["cec_nodes"] += int(played.info.get("nodes", 0) or 0)
                board.push(played.move)
            else:
                clock_before = time.monotonic()
                played = sf.play(board, sf_limit, game=game_token)
                clocks[not cec_colour] += plan["inc_s"] - (time.monotonic() - clock_before)
                board.push(played.move)
            record["plies"] = len(board.move_stack)
    except Exception as exc:  # noqa: BLE001 - a worker must report, not die
        # Anything else (Stockfish trouble, a bug of this tool) is not an
        # error of the CEC engine; the game is reported as not played.
        record["termination"] = "tool_failure"
        record["tool_failure"] = f"{type(exc).__name__}: {exc}"[:300]
    finally:
        engine_log.removeHandler(watch)
        engine_log.setLevel(previous_level)
        for engine in (cec, sf):
            if engine is not None:
                try:
                    engine.quit()
                except Exception:  # noqa: BLE001
                    try:
                        engine.close()
                    except Exception:  # noqa: BLE001
                        pass
    record["wall_s"] = round(time.monotonic() - started, 3)
    return record


def load_done(path, header):
    done = {}
    if not os.path.exists(path):
        return done
    try:
        with open(path, "r", encoding="utf-8") as handle:
            first = json.loads(handle.readline() or "{}")
            if first != header:
                return {}
            for line in handle:
                line = line.strip()
                if line:
                    item = json.loads(line)
                    done[item["index"]] = item
    except (OSError, ValueError, KeyError):
        return {}
    return done


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--games", type=int, default=REQUIRED_GAMES)
    parser.add_argument("--jobs", type=int, default=2, help="concurrent games")
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--family", default="alphabeta")
    parser.add_argument("--base-budget", type=int, default=None, help="B (default: configuration)")
    parser.add_argument("--talent-permille", type=int, default=400, help="share of awakened profiles")
    parser.add_argument("--stockfish-nodes", type=int, default=20000, help="Stockfish nodes per move")
    parser.add_argument("--max-plies", type=int, default=300)
    parser.add_argument("--watchdog", type=float, default=60.0, help="seconds without an answer that count as no response")
    parser.add_argument("--config", default=None)
    parser.add_argument("--openings", default=None)
    parser.add_argument("--report", default=None)
    parser.add_argument("--date", default=None)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    try:
        import chess
        import chess.engine  # noqa: F401
    except ImportError as exc:
        raise ConfigError(f"python-chess is needed for this tool (a development aid): {exc}") from exc

    config = Config.load(args.config)
    args.family = families.parse_family(args.family, config)
    base_budget = int(args.base_budget or config.base_budget)
    stockfish_path = config.stockfish_path
    if not os.path.exists(stockfish_path):
        raise ConfigError(f"Stockfish not found at {stockfish_path}")
    openings_path = args.openings or config.openings_path
    opening_set = load_set(openings_path) if os.path.exists(openings_path) else {"openings": [STARTPOS_OPENING]}
    openings = opening_set["openings"]
    ladder = [int(x) for x in config.stockfish.get("elo_ladder", [1500, 1700, 1900, 2100, 2300])]
    build = engine_build_info(config.engine_path, config.root)
    settings = {
        "engine": config.engine_path,
        "stockfish": stockfish_path,
        "hash_mb": int(config.engine.get("hash_mb", 16)),
        "base_budget": base_budget,
        "stockfish_nodes": int(args.stockfish_nodes),
        "max_plies": int(args.max_plies),
        "watchdog_s": float(args.watchdog),
    }
    header = {
        "seed": args.seed,
        "family": args.family,
        "base_budget": base_budget,
        "talent_permille": args.talent_permille,
        "stockfish_nodes": settings["stockfish_nodes"],
        "max_plies": settings["max_plies"],
        "engine_binary": build["binary_sha256"],
        "openings": measure.opening_set_digest(openings),
        "ladder": ladder,
    }
    digest = profiles.profile_hash(header)[:10]
    milestone = measure.milestone_of(args.family)
    data_path = os.path.join(config.root, "data", milestone, f"stockfish-external-{digest}.jsonl")
    report_name = "m2-stockfish-external" if milestone == "m2" else f"m3-stockfish-external-{args.family}"
    report_path = args.report or os.path.join(config.root, "reports", f"{report_name}.md")
    os.makedirs(os.path.dirname(data_path), exist_ok=True)

    done = load_done(data_path, header)
    plans = [
        plan_game(i, args.seed, args.family, openings, ladder, base_budget, args.talent_permille)
        for i in range(args.games)
    ]
    pending = [p for p in plans if p["index"] not in done]
    started = time.monotonic()
    with open(data_path, "w", encoding="utf-8", newline="\n") as out:
        out.write(json.dumps(header, sort_keys=True) + "\n")
        for index in sorted(done):
            out.write(json.dumps(done[index], sort_keys=True) + "\n")
        out.flush()
        if pending:
            workers = max(1, int(args.jobs))
            context = multiprocessing.get_context("spawn")
            with concurrent.futures.ProcessPoolExecutor(max_workers=workers, mp_context=context) as pool:
                futures = [pool.submit(play_one, plan, settings) for plan in pending]
                for count, future in enumerate(concurrent.futures.as_completed(futures), 1):
                    record = future.result()
                    done[record["index"]] = record
                    out.write(json.dumps(record, sort_keys=True) + "\n")
                    out.flush()
                    if not args.quiet and (count % 10 == 0 or count == len(futures)):
                        errors = sum(len(r["errors"]) for r in done.values())
                        print(
                            f"[stockfish-external] {count}/{len(futures)} played, errors {errors}, "
                            f"{time.monotonic() - started:.0f}s",
                            file=sys.stderr,
                            flush=True,
                        )

    records = [done[p["index"]] for p in plans if p["index"] in done]
    played = [r for r in records if r["termination"] != "tool_failure"]
    tool_failures = [r for r in records if r["termination"] == "tool_failure"]
    error_counts = {kind: 0 for kind in ERROR_KO}
    for record in played:
        for error in record["errors"]:
            error_counts[error["kind"]] = error_counts.get(error["kind"], 0) + 1
    error_total = sum(error_counts.values())
    clean = error_total == 0 and not tool_failures and len(played) == len(plans)
    full = len(played) >= REQUIRED_GAMES and base_budget == config.base_budget
    if not clean:
        verdict = "**실패.** "
    elif full:
        verdict = "**통과.** "
    else:
        verdict = f"**부분 실행 (오류 없음, 완료 조건 {REQUIRED_GAMES:,}판은 아직 미충족).** "

    try:
        import chess.engine as ce

        sf = ce.SimpleEngine.popen_uci([stockfish_path], timeout=20)
        sf_name = sf.id.get("name", "?")
        sf.quit()
    except Exception:  # noqa: BLE001
        sf_name = "?"

    if milestone == "m2":
        title = "마일스톤 2 안정성 리포트: 외부 UCI 도구로 스톡피시와 둔 대국"
    else:
        title = f"마일스톤 3 {families.family_ko(args.family)} 안정성 리포트: 외부 UCI 도구로 스톡피시와 둔 대국"
    lines = [f"# {title}", ""]
    lines += measure.markdown_table(
        ["항목", "값"],
        [
            ("작성일", args.date or time.strftime("%Y-%m-%d")),
            ("엔진 빌드 해시", f"`{build['label']}` (바이너리 SHA-256 `{build['binary_sha256'][:16]}`)"),
            ("가문", args.family),
            ("기준 예산 B", f"{base_budget:,} 노드"),
            ("가문 환율", measure.format_rates(config) + " (이 대국에서는 쓰지 않습니다: 예산 시계가 아니라 표준 UCI 제한으로 둡니다)"),
            ("판 수", f"{len(played):,} (계획 {len(plans):,})"),
            ("실행 시드", str(args.seed)),
            ("외부 UCI 도구", f"python-chess {chess.__version__} (`chess.engine`)"),
            ("상대", f"{sf_name}, 수당 {settings['stockfish_nodes']:,} 노드, UCI_Elo {ladder} 또는 제한 없음"),
            ("오프닝 모음", f"`{measure.display_path(openings_path, config.root)}` ({len(openings)}개)"),
            ("동시 경기 수", str(args.jobs)),
        ],
    )
    lines += [
        "",
        "## 결론",
        "",
        verdict
        + f"계획한 {len(plans):,}판 중 {len(played):,}판을 두었고, 엔진 오류는 {error_total}건입니다"
        + (f" (도구나 스톡피시 쪽 문제로 두지 못한 판 {len(tool_failures)}건)." if tool_failures else "."),
        "",
        "명세의 안정성 조건 가운데 \"가문마다 외부 UCI 도구로 스톡피시와 1,000판\"에 해당합니다. "
        "나머지 절반(자체 실행기로 리그 예산 5,000판)은 `reports/m2-stability.md`에 있습니다.",
        "",
        "## 엔진 오류",
        "",
    ]
    lines += measure.markdown_table(
        ["항목", "건수", "기준"], [(ERROR_KO[kind], error_counts[kind], 0) for kind in ERROR_KO]
    )
    examples = [(r["index"], e) for r in played for e in r["errors"]][:10]
    if examples:
        lines += ["", "오류 내역(앞에서 10건):", ""]
        lines += [f"- {index}번 판, {e['ply']}수째, {e['kind']}: `{e['detail']}`" for index, e in examples]
    lines += ["", "## 제한 방식별 판 수", ""]
    rows = []
    for mode in MODES:
        group = [r for r in played if r["mode"] == mode]
        rows.append(
            (
                MODE_KO[mode],
                len(group),
                sum(len(r["errors"]) for r in group),
                f"{sum(r['plies'] for r in group) / len(group):.0f}" if group else "-",
            )
        )
    lines += measure.markdown_table(["CEC 엔진의 제한", "판 수", "엔진 오류", "판당 평균 수"], rows)
    wins = sum(1 for r in played if (r["result"] == "1-0") == r["cec_white"] and r["result"] in ("1-0", "0-1"))
    draws = sum(1 for r in played if r["result"] == "1/2-1/2")
    losses = len(played) - wins - draws
    stages = {}
    for r in played:
        stages[r["stage"]] = stages.get(r["stage"], 0) + 1
    terminations = {}
    for r in played:
        terminations[r["termination"]] = terminations.get(r["termination"], 0) + 1
    lines += [
        "",
        "## 대국 내용",
        "",
        f"- CEC 엔진 기준 {wins}승 {draws}무 {losses}패. 상대 강도와 제한이 판마다 달라서 강도 측정값은 아닙니다.",
        "- 프로필은 판마다 능력치, 성향, 각성 차수와 약점, 가문 팩 세기를 전체 범위에서 뽑았습니다: "
        + ", ".join(f"{'보통' if stage == 0 else str(stage) + '차 각성'} {count}판" for stage, count in sorted(stages.items())),
        "- 종료 사유: " + ", ".join(f"{name} {count}판" for name, count in sorted(terminations.items(), key=lambda kv: -kv[1])),
        "- 합법수 검사와 종료 판정은 python-chess가 했습니다(무승부 주장 포함). 판은 최대 "
        f"{settings['max_plies']}수에서 끊었습니다.",
        f"- 응답 없음은 한 수에 {settings['watchdog_s']:.0f}초 넘게 답이 없을 때로 셌습니다.",
        "",
        "## 계산량",
        "",
        f"- 대국 {len(played):,}판, 경기 시간 합계(벽시계) {sum(r.get('wall_s', 0) for r in played):,.0f}초, "
        f"CEC 엔진이 둔 수 {sum(r['cec_moves'] for r in played):,}수, 보고한 노드 합계 {sum(r['cec_nodes'] for r in played):,}",
        "",
    ]
    measure.write_report(report_path, lines)
    word = "PASS" if (clean and full) else ("PARTIAL (clean)" if clean else "FAIL")
    print(f"stockfish-external: {len(played)}/{len(plans)} games, engine errors {error_total} -> {word}")
    return 0 if (clean and full) else (3 if clean else 1)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
