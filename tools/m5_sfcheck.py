#!/usr/bin/env python3
"""Stockfish direction check of the commentary events (spec "해설 (5)":
"무작위로 뽑은 블런더·희생 이벤트 100건 중 90건 이상이 제한 없는 스톡피시의
평가와 같은 방향이다"; docs/m5-spectator.md 16.1).

From the confirmed blunders and sacrifices of a broadcast database (the
`events` table) the tool draws a sample with a fixed seed and evaluates the
positions again with Stockfish at full strength (no UCI_LimitStrength, one
thread, a fixed number of nodes per evaluation, a new game and a cleared
hash before every evaluation, so the values do not depend on the order).
A position is sent as the game's start position and its moves (`position
fen START moves ...`), so Stockfish knows the game's repetitions;
--no-history sends the stored FEN alone (the first measurement did).

    blunder    the position before the move (Stockfish's best value) and the
               position after it. Same direction when, from the mover's
               side, best value before - value after >= 1 pawn.
    sacrifice  the position just before the sacrificing move and the quiet
               point where the material has not come back (the event's
               quiet_after_ply, the point the runner measured the drop at).
               Same direction when the mover's value does not fall by more
               than 1 pawn between the two.

The value of an evaluation is the score of the last info line with an
exact score: lines with "lowerbound" or "upperbound" are not values (the
search had not settled that iteration). Every case keeps the depth reached
and whether the search's last score line was such a bound, because a
verdict near the 1-pawn line can turn on this convention and on the node
count (docs/m5-spectator.md 25.4).

The share of agreeing cases is reported with its 95% Wilson interval. The
check passes with at least --need agreeing cases (default: 90% of --sample,
rounded up, so 90 of 100) in a full sample of --sample (100); exit code 1
otherwise. A case whose positions are not stored, or a sacrifice without its
quiet point, is left out of the pool and counted in the report.

It reads computed games, so a league whose broadcast is not finished needs
--spoilers (as tools/m5_events.py).

The tool talks UCI to Stockfish itself (league/cec/uci.py, standard library
only); python-chess is not needed. At most --jobs Stockfish processes run at
once (default 1).

    python3 tools/m5_sfcheck.py --db data/watch/exhibition.sqlite --jobs 2 --report out.md
"""

import argparse
import contextlib
import json
import math
import os
import random
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LEAGUE = os.path.join(ROOT, "league")
TOOLS = os.path.dirname(os.path.abspath(__file__))
for folder in (LEAGUE, TOOLS):
    if folder not in sys.path:
        sys.path.insert(0, folder)

import m5_events  # noqa: E402
from cec.elo import wilson_interval  # noqa: E402

KINDS = ("blunder", "sacrifice")
KIND_KO = {"blunder": "블런더", "sacrifice": "희생"}
THRESHOLD_CP = 100
DEFAULT_SAMPLE = 100
NEED_SHARE = 0.9
DEFAULT_SEED = 2026
# Information in the report: blunders where Stockfish already has the mover
# this far behind before the move (the audit found most disagreements there).
LOST_BEFORE_CP = -450
DEFAULT_NODES = 2_000_000
EVAL_TIMEOUT_S = 600.0


# -- the cases -------------------------------------------------------------------------


def need_for(sample):
    """Agreeing cases needed in a sample: 90% of it, rounded up."""
    return math.ceil(NEED_SHARE * sample - 1e-9)


def load_pool(db, games, dropped=None):
    """Every confirmed blunder and sacrifice of the given games, with the
    positions the check needs, in a fixed order (job id, ply, kind).
    Events that cannot be judged are counted in `dropped` (a dict):
    "no_quiet_point" (a sacrifice without quiet_after_ply) and
    "no_position" (a needed position is not stored)."""
    if dropped is None:
        dropped = {}
    dropped.setdefault("no_quiet_point", 0)
    dropped.setdefault("no_position", 0)
    by_id = {g["id"]: g for g in games}
    rows = db.execute(
        "SELECT id, game_id, ply, kind, side, data_json FROM events WHERE confirmed = 1 AND kind IN (?, ?)",
        KINDS,
    ).fetchall()
    pool = []
    fens = {}
    for row in rows:
        game = by_id.get(row["game_id"])
        if game is None:
            continue
        if row["game_id"] not in fens:
            start = db.execute("SELECT start_fen, opening_fen FROM games WHERE id = ?", (row["game_id"],)).fetchone()
            moves = {
                m["ply"]: dict(m)
                for m in db.execute("SELECT ply, side, move, san, fen FROM moves WHERE game_id = ?", (row["game_id"],))
            }
            fens[row["game_id"]] = (start["start_fen"] or start["opening_fen"], moves)
        start_fen, moves = fens[row["game_id"]]
        data = json.loads(row["data_json"] or "{}")
        if row["kind"] == "sacrifice" and not data.get("quiet_after_ply"):
            dropped["no_quiet_point"] += 1
            continue
        case = make_case(game["job_id"], row["ply"], row["kind"], row["side"], data, start_fen, moves)
        if case is None:
            dropped["no_position"] += 1
        else:
            pool.append(case)
    pool.sort(key=lambda c: (c["job_id"], c["ply"], c["kind"]))
    return pool


def fen_after(start_fen, moves, ply):
    """The FEN after `ply` plies of the game (ply 0: the start)."""
    if ply <= 0:
        return start_fen
    move = moves.get(ply)
    return None if move is None else move.get("fen")


def moves_to(moves, ply):
    """The UCI moves of plies 1..ply, or None when one is not stored."""
    out = []
    for p in range(1, ply + 1):
        move = (moves.get(p) or {}).get("move")
        if not move:
            return None
        out.append(move)
    return tuple(out)


def make_case(job_id, ply, kind, side, data, start_fen, moves):
    """A case dict, or None when a needed position is not stored (or a
    sacrifice has no quiet point)."""
    before = fen_after(start_fen, moves, ply - 1)
    if kind == "blunder":
        later_ply = ply
    elif data.get("quiet_after_ply"):
        later_ply = int(data["quiet_after_ply"])
    else:
        return None
    later = fen_after(start_fen, moves, later_ply)
    if not before or not later or not start_fen:
        return None
    line_before = moves_to(moves, ply - 1)
    line_later = moves_to(moves, later_ply)
    if line_before is None or line_later is None:
        return None
    move = moves.get(ply) or {}
    sign = 1 if side == "w" else -1
    ref_before = data.get("before_cp")
    ref_after = data.get("after_cp")
    return {
        "job_id": job_id,
        "ply": int(ply),
        "kind": kind,
        "side": side,
        "san": move.get("san") or move.get("move"),
        "later_ply": later_ply,
        "fen_before": before,
        "fen_later": later,
        # The positions as Stockfish gets them: (FEN, start FEN, moves).
        "pos_before": (before, start_fen, line_before),
        "pos_later": (later, start_fen, line_later),
        # The referee's values, from the mover's side (for the report).
        "ref_before": None if ref_before is None else sign * int(ref_before),
        "ref_after": None if ref_after is None else sign * int(ref_after),
        "material_drop": data.get("material_drop"),
    }


def draw_sample(pool, size, seed):
    """`size` cases drawn with random.Random(seed) from the pool (all of
    them when the pool is smaller), returned in pool order."""
    if len(pool) <= size:
        return list(pool)
    picked = sorted(random.Random(seed).sample(range(len(pool)), size))
    return [pool[i] for i in picked]


def side_to_move(fen):
    parts = (fen or "").split()
    return parts[1] if len(parts) > 1 else "w"


def mover_value(value, fen, mover):
    """A side-to-move value of `fen` seen from `mover`."""
    if value is None:
        return None
    return value if side_to_move(fen) == mover else -value


def judge(case, before_value, later_value, threshold_cp=THRESHOLD_CP):
    """Fills in the Stockfish values (side-to-move values of the two
    positions) and the verdict of a case."""
    before = mover_value(before_value, case["fen_before"], case["side"])
    later = mover_value(later_value, case["fen_later"], case["side"])
    out = dict(case, sf_before=before, sf_later=later)
    if before is None or later is None:
        out.update(diff=None, agrees=None)
        return out
    diff = before - later  # how far the mover's value fell
    out["diff"] = diff
    if case["kind"] == "blunder":
        out["agrees"] = diff >= threshold_cp
    else:
        out["agrees"] = diff <= threshold_cp
    return out


def check(cases, evaluate, threshold_cp=THRESHOLD_CP):
    """Judges every case with `evaluate(position) -> side-to-move
    centipawns` (a position is a case's pos_before / pos_later)."""
    return [judge(c, evaluate(c["pos_before"]), evaluate(c["pos_later"]), threshold_cp) for c in cases]


def position_of(case_position, history=True):
    """The position sent to Stockfish: (FEN, start FEN, moves), or the FEN
    alone (start FEN None, no moves) without the history."""
    fen, start, moves = case_position
    return (fen, start, moves) if history and moves else (fen, None, ())


def tally(results, need=None, sample=DEFAULT_SAMPLE):
    """`need` None: need_for(sample)."""
    if need is None:
        need = need_for(sample)
    by_kind = {}
    for kind in KINDS:
        mine = [r for r in results if r["kind"] == kind]
        by_kind[kind] = {"cases": len(mine), "agree": sum(1 for r in mine if r["agrees"]),
                         "unknown": sum(1 for r in mine if r["agrees"] is None)}
    total = len(results)
    agree = sum(1 for r in results if r["agrees"])
    low, high = wilson_interval(agree, total)
    full = total >= sample
    return {
        "cases": total,
        "agree": agree,
        "share": agree / total if total else None,
        "wilson": [low, high],
        "by_kind": by_kind,
        "need": need,
        "sample": sample,
        "full_sample": full,
        "passed": full and agree >= need,
    }


# -- Stockfish -------------------------------------------------------------------------


class UciEvaluator:
    """Evaluations with up to `jobs` UCI engine processes (an idle one is
    reused, also by later calls). Every evaluation starts with ucinewgame
    and a cleared hash, so a value depends on the position and the node
    count only."""

    def __init__(self, command, nodes=DEFAULT_NODES, hash_mb=16, threads=1, jobs=1, timeout=EVAL_TIMEOUT_S):
        self.command = command if isinstance(command, list) else [command]
        self.nodes = int(nodes)
        self.hash_mb = int(hash_mb)
        self.threads = int(threads)
        self.jobs = max(1, int(jobs))
        self.timeout = float(timeout)
        self.engines = []
        self.version = None
        self._idle = []
        self._lock = threading.Lock()
        self.evaluations = 0

    def _acquire(self):
        """An idle engine, or a new one (at most `jobs` evaluations run at
        once, so at most `jobs` engines are made)."""
        with self._lock:
            if self._idle:
                return self._idle.pop()
        from cec.uci import UciEngine

        engine = UciEngine(self.command, name="stockfish", command_timeout=self.timeout)
        engine.start()
        if engine.has_option("Threads"):
            engine.set_option("Threads", self.threads)
        if engine.has_option("Hash"):
            engine.set_option("Hash", self.hash_mb)
        if engine.has_option("UCI_LimitStrength"):
            engine.set_option("UCI_LimitStrength", False)
        engine.is_ready()
        with self._lock:
            self.engines.append(engine)
            self.version = self.version or engine.id_name
        return engine

    def _release(self, engine):
        with self._lock:
            self._idle.append(engine)

    def evaluate(self, position):
        """{"value": side-to-move centipawns (mates mapped like the referee),
        "bestmove", "depth", "nodes", "mate", "ended_on_bound"} of a
        position: a FEN, or (FEN, start FEN, moves) sent as the start
        position and its moves."""
        from cec.uci import score_to_cp

        fen, start, moves = (position, None, ()) if isinstance(position, str) else position
        engine = self._acquire()
        try:
            engine.new_game()
            if engine.has_option("Clear Hash"):
                engine.set_option("Clear Hash")
            engine.is_ready()
            if start and moves:
                engine.set_position(start, list(moves))
            else:
                engine.set_position(fen)
            info, bestmove, ended_on_bound = self._search(engine)
        except BaseException:
            # A broken engine is not handed out again.
            with contextlib.suppress(Exception):
                engine.close()
            raise
        self._release(engine)
        with self._lock:
            self.evaluations += 1
        kind, score = info.get("score_kind"), info.get("score_value")
        return {"value": score_to_cp(kind, score), "bestmove": bestmove, "depth": info.get("depth"),
                "nodes": info.get("nodes"), "mate": score if kind == "mate" else None,
                "ended_on_bound": ended_on_bound}

    def _search(self, engine):
        """(last info line with an exact score, bestmove, whether the last
        score line was a lowerbound/upperbound one) of `go nodes N`.

        UciEngine.go keeps only info lines with a node count (the lines a
        player's move is decided by); a finished position has none:
        Stockfish answers a checkmate with "info depth 0 score mate 0" and a
        stalemate with "info depth 0 score cp 0", then "bestmove (none)".
        So the lines are read here, with the engine's own line reader."""
        from cec.uci import parse_info

        engine._send(f"go nodes {self.nodes}")
        deadline = time.monotonic() + self.timeout
        last = {}
        bound = False
        while True:
            line = engine._read(deadline)
            if line.startswith("info"):
                info = parse_info(line)
                if info and "score_kind" in info:
                    bound = info.get("bound") is not None
                    if not bound:
                        last = info
                continue
            if line.startswith("bestmove"):
                tokens = line.split()
                return last, (tokens[1] if len(tokens) > 1 else None), bound

    def evaluate_all(self, fens, progress=None):
        """{position: evaluation} of distinct positions (FENs or (FEN, start
        FEN, moves) tuples), `jobs` at a time."""
        fens = list(dict.fromkeys(fens))
        out = {}
        queue = list(reversed(fens))
        errors = []

        def work():
            while True:
                with self._lock:
                    if not queue or errors:
                        return
                    fen = queue.pop()
                try:
                    result = self.evaluate(fen)
                except Exception as exc:  # noqa: BLE001 - reported once, stops the others
                    with self._lock:
                        errors.append(exc)
                    return
                with self._lock:
                    out[fen] = result
                    done = len(out)
                if progress:
                    progress(done, len(fens))

        threads = [threading.Thread(target=work, name=f"sf-{i}", daemon=True) for i in range(min(self.jobs, len(fens)))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        if errors:
            raise errors[0]
        return out

    def close(self):
        for engine in self.engines:
            with contextlib.suppress(Exception):
                engine.close()
        self.engines = []
        self._idle = []


# -- the run -------------------------------------------------------------------------------


def run(db_path, league_name=None, sample=DEFAULT_SAMPLE, seed=DEFAULT_SEED, need=None,
        evaluator=None, threshold_cp=THRESHOLD_CP, log=print, history=True):
    dropped = {}
    with contextlib.closing(m5_events.connect(db_path)) as db:
        league = m5_events.find_league(db, league_name)
        games = m5_events.games_of(db, league["run_id"], league["planned"])
        pool = load_pool(db, games, dropped)
    cases = draw_sample(pool, sample, seed)
    for case in cases:
        case["pos_before"] = position_of(case["pos_before"], history)
        case["pos_later"] = position_of(case["pos_later"], history)
    pool_counts = {k: sum(1 for c in pool if c["kind"] == k) for k in KINDS}
    log(f"{len(pool)} confirmed blunders and sacrifices in {len(games)} games "
        f"({pool_counts['blunder']} blunders, {pool_counts['sacrifice']} sacrifices); {len(cases)} drawn (seed {seed})")
    if any(dropped.values()):
        log(f"left out: {dropped['no_quiet_point']} sacrifice(s) without a quiet point, "
            f"{dropped['no_position']} event(s) whose positions are not stored")
    positions = [c["pos_before"] for c in cases] + [c["pos_later"] for c in cases]
    started = time.monotonic()

    def progress(done, total):
        if done == total or done % 20 == 0:
            log(f"  {done}/{total} positions evaluated ({time.monotonic() - started:.0f} s)")

    evaluations = evaluator.evaluate_all(positions, progress)
    results = check(cases, lambda pos: evaluations[pos]["value"], threshold_cp)
    for r in results:
        before, later = evaluations[r["pos_before"]], evaluations[r["pos_later"]]
        r["sf_best_before"] = before["bestmove"]
        r["sf_depth"] = [before.get("depth"), later.get("depth")]
        r["sf_bound"] = [bool(before.get("ended_on_bound")), bool(later.get("ended_on_bound"))]
        r["moves_sent"] = [len(r["pos_before"][2]), len(r["pos_later"][2])]
        del r["pos_before"], r["pos_later"]
    summary = tally(results, need, sample)
    depths = [d for r in results for d in r["sf_depth"] if d is not None]
    blunders = [r for r in results if r["kind"] == "blunder" and r["sf_before"] is not None]
    lost = [r for r in blunders if r["sf_before"] <= LOST_BEFORE_CP]
    rest = [r for r in blunders if r["sf_before"] > LOST_BEFORE_CP]
    summary.update({
        "db": os.path.abspath(db_path),
        "league": {k: league[k] for k in ("name", "run_name", "engine_binary", "base_budget", "phase")},
        "games": len(games),
        "pool": len(pool),
        "pool_by_kind": pool_counts,
        "seed": seed,
        "threshold_cp": threshold_cp,
        "stockfish": getattr(evaluator, "version", None),
        "nodes": getattr(evaluator, "nodes", None),
        "threads": getattr(evaluator, "threads", None),
        "hash_mb": getattr(evaluator, "hash_mb", None),
        "jobs": getattr(evaluator, "jobs", None),
        "evaluations": len(evaluations),
        "seconds": round(time.monotonic() - started, 1),
        "history": history,
        "dropped": dropped,
        "bound_endings": sum(1 for e in evaluations.values() if e.get("ended_on_bound")),
        "depth_range": [min(depths), max(depths)] if depths else None,
        "near_threshold": sum(1 for r in results if r["diff"] is not None and abs(r["diff"] - threshold_cp) <= 50),
        "blunders_by_sf_before": {
            "limit_cp": LOST_BEFORE_CP,
            "lost": {"cases": len(lost), "agree": sum(1 for r in lost if r["agrees"])},
            "rest": {"cases": len(rest), "agree": sum(1 for r in rest if r["agrees"])},
        },
        "results": results,
    })
    return summary


def _pawns(cp):
    if cp is None:
        return "-"
    if abs(cp) >= 30000:
        return ("+" if cp > 0 else "-") + f"M{32000 - abs(cp)}"
    return f"{cp / 100:+.2f}"


def _pct(value):
    return "-" if value is None else f"{value * 100:.1f}%"


def report_lines(summary):
    league = summary["league"]
    low, high = summary["wilson"]
    lines = [
        "# 스톡피시 방향 검사",
        "",
        f"- 데이터베이스: `{summary['db']}`",
        f"- 리그: `{league['name']}` (실행 이름 `{league['run_name']}`), B {int(league['base_budget'] or 0):,}, "
        f"엔진 빌드 `{league['engine_binary'][:12]}…`, 저장된 판 {summary['games']:,}",
        f"- 스톡피시: {summary['stockfish'] or '?'}, 실력 제한 없음, 스레드 {summary['threads']}, 해시 {summary['hash_mb']} MB, "
        f"평가마다 {summary['nodes']:,} 노드, 평가마다 새 판(ucinewgame)과 해시 비우기, 동시 {summary['jobs']}개",
        "- 포지션: " + ("판의 시작 포지션과 거기까지의 수(`position fen 시작 moves …`), 반복 이력이 들어감"
                       if summary.get("history", True) else "저장된 FEN만(`position fen …`), 수 이력 없음"),
        "- 값: 정확한 점수가 있는 마지막 info 줄의 값. `lowerbound`·`upperbound` 줄은 값으로 쓰지 않음"
        f"(마지막 점수 줄이 그런 줄로 끝난 평가 {summary.get('bound_endings', 0)}개)"
        + (f", 깊이 {summary['depth_range'][0]}~{summary['depth_range'][1]}" if summary.get("depth_range") else ""),
        f"- 표본: 확정된 블런더 {summary['pool_by_kind']['blunder']:,}건과 희생 {summary['pool_by_kind']['sacrifice']:,}건"
        f"(모두 {summary['pool']:,}건)에서 시드 {summary['seed']}로 {summary['cases']}건"
        + ("" if not any((summary.get("dropped") or {}).values()) else
           f"; 판단할 수 없어 뺀 이벤트: 조용한 지점 없는 희생 {summary['dropped']['no_quiet_point']}건, "
           f"포지션이 저장되지 않은 이벤트 {summary['dropped']['no_position']}건"),
        f"- 평가한 포지션 {summary['evaluations']}개, {summary['seconds']:.0f}초",
        "",
        "## 기준",
        "",
        f"- 블런더: 둔 쪽 기준 \"직전 포지션의 최선 값 − 둔 뒤 값\"이 {summary['threshold_cp'] / 100:g}폰 이상이면 같은 방향.",
        f"- 희생: 희생 수 직전 포지션과 기물이 돌아오지 않은 조용한 지점(이벤트의 `quiet_after_ply`) 사이에서 둔 쪽 기준 평가가 "
        f"{summary['threshold_cp'] / 100:g}폰 넘게 떨어지지 않으면 같은 방향.",
        "",
        "## 결과",
        "",
        "| 종류 | 건수 | 같은 방향 | 비율 |",
        "|---|---|---|---|",
    ]
    for kind in KINDS:
        entry = summary["by_kind"][kind]
        share = entry["agree"] / entry["cases"] if entry["cases"] else None
        lines.append(f"| {KIND_KO[kind]} | {entry['cases']} | {entry['agree']} | {_pct(share)} |")
    lines.append(f"| 합계 | {summary['cases']} | {summary['agree']} | {_pct(summary['share'])} |")
    verdict = "통과" if summary["passed"] else ("표본 부족" if not summary["full_sample"] else "미달")
    lines += [
        "",
        f"- 같은 방향 {summary['agree']} / {summary['cases']} = {_pct(summary['share'])}, "
        f"95% 구간(윌슨) {_pct(low)} ~ {_pct(high)}",
        f"- 기준: {summary['sample']}건 중 {summary['need']}건 이상 → **{verdict}**",
    ]
    if summary.get("near_threshold") is not None:
        lines.append(f"- 떨어진 값이 기준(1폰)에서 ±0.5폰 안인 사례 {summary['near_threshold']}건: 이 사례들은 노드 수와 "
                     "값을 읽는 방법에 따라 판정이 바뀔 수 있습니다.")
    split = summary.get("blunders_by_sf_before")
    if split:
        lost, rest = split["lost"], split["rest"]
        share = (lambda e: _pct(e["agree"] / e["cases"]) if e["cases"] else "-")
        lines.append(f"- 블런더를 스톡피시의 둔 수 전 값으로 나눔(참고): 둔 쪽이 이미 {split['limit_cp'] / 100:+.1f}폰 이하 "
                     f"{lost['agree']}/{lost['cases']}({share(lost)}), 그 밖 {rest['agree']}/{rest['cases']}({share(rest)})")
    disagree = [r for r in summary["results"] if not r["agrees"]]
    lines += ["", "## 다른 방향인 사례", ""]
    if not disagree:
        lines.append("없음")
    else:
        lines += [
            "| 판 | 수 | 종류 | 둔 수 | 심판(전 → 후) | 스톡피시(전 → 후) | 떨어진 값 | 스톡피시 최선 | 깊이(전/후) |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
        for r in disagree:
            later = "" if r["kind"] == "blunder" else f" (조용한 지점 {r['later_ply']}수)"
            depth = "/".join(f"{d if d is not None else '-'}{'*' if b else ''}"
                             for d, b in zip(r.get("sf_depth") or [None, None], r.get("sf_bound") or [False, False]))
            lines.append(
                f"| `{r['job_id']}` | {r['ply']}{later} | {KIND_KO[r['kind']]} | {r['san']} "
                f"| {_pawns(r['ref_before'])} → {_pawns(r['ref_after'])} | {_pawns(r['sf_before'])} → "
                f"{_pawns(r['sf_later'])} | {_pawns(r['diff'])} | {r.get('sf_best_before') or '-'} | {depth} |"
            )
        lines += ["", "값은 둔 쪽 기준 폰 단위입니다(M은 메이트까지의 수). 깊이의 *는 탐색의 마지막 점수 줄이 "
                  "`lowerbound`·`upperbound` 줄이었다는 뜻입니다(값은 그 앞의 정확한 줄)."]
    return lines


def build_parser():
    p = argparse.ArgumentParser(prog="tools/m5_sfcheck.py",
                                description="Stockfish direction check of sampled confirmed blunders and sacrifices")
    p.add_argument("--db", required=True, help="broadcast database (data/watch/exhibition.sqlite)")
    p.add_argument("--league", default=None, help="exhibition league name (default: the active one)")
    p.add_argument("--config", default=None, help="league.toml ([stockfish] path and hash)")
    p.add_argument("--stockfish", default=None, help="Stockfish binary (default: [stockfish] path)")
    p.add_argument("--sample", type=int, default=DEFAULT_SAMPLE, help="cases to draw (default %(default)s)")
    p.add_argument("--need", type=int, default=None,
                   help="agreeing cases needed (default: 90%% of --sample, rounded up)")
    p.add_argument("--seed", type=int, default=DEFAULT_SEED, help="sampling seed (default %(default)s)")
    p.add_argument("--nodes", type=int, default=DEFAULT_NODES, help="nodes per evaluation (default %(default)s)")
    p.add_argument("--jobs", type=int, default=1, help="Stockfish processes at once (default %(default)s)")
    p.add_argument("--no-history", action="store_true",
                   help="send the stored FEN alone instead of the start position and the moves")
    p.add_argument("--spoilers", action="store_true",
                   help="check a league whose broadcast is not finished (reads computed games not on air yet)")
    p.add_argument("--report", default=None, help="write a Korean markdown report here")
    p.add_argument("--json", default=None, help="write the summary and every case as JSON here")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.sample < 1 or args.jobs < 1 or args.nodes < 1:
        print("error: --sample, --jobs and --nodes must be at least 1", file=sys.stderr)
        return 2
    from cec.config import Config

    reason = m5_events.spoiler_guard(args.db, args.league, args.spoilers)
    if reason:
        print(f"error: {reason}", file=sys.stderr)
        return 2
    config = Config.load(args.config)
    path = args.stockfish or config.stockfish_path
    if not (os.path.isfile(path) and os.access(path, os.X_OK)):
        print(f"error: Stockfish not found: {path}", file=sys.stderr)
        return 2
    evaluator = UciEvaluator([path], nodes=args.nodes, hash_mb=int(config.stockfish.get("hash_mb", 16)), threads=1,
                             jobs=args.jobs)
    try:
        summary = run(args.db, args.league, args.sample, args.seed, args.need, evaluator,
                      history=not args.no_history)
    finally:
        evaluator.close()
    low, high = summary["wilson"]
    for kind in KINDS:
        entry = summary["by_kind"][kind]
        print(f"{kind}: {entry['agree']} of {entry['cases']} agree")
    print(f"total: {summary['agree']} of {summary['cases']} agree ({_pct(summary['share'])}, "
          f"95% Wilson {_pct(low)} .. {_pct(high)}); need {summary['need']} of {summary['sample']}: "
          + ("passed" if summary["passed"] else ("sample too small" if not summary["full_sample"] else "FAILED")))
    if args.report:
        folder = os.path.dirname(os.path.abspath(args.report))
        os.makedirs(folder, exist_ok=True)
        with open(args.report, "w", encoding="utf-8", newline="\n") as handle:
            handle.write("\n".join(report_lines(summary)) + "\n")
        print(f"report written to {args.report}")
    if args.json:
        with open(args.json, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(summary, handle, ensure_ascii=False, indent=1)
            handle.write("\n")
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
