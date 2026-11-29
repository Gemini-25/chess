#!/usr/bin/env python3
"""Milestone 3 decision matches (docs/m3-families.md 13, "판정 대국").

Not a formal measurement: a small match that decides whether a family's
design goes on. For every family given, the standard player at budget 1x
and 4x plays the standard alpha-beta player at 1x on the node clock
(B = 2,000 by default: base 30 x B, increment B / 2), 40 games each, through
the in-process match example `engine/examples/abmatch.rs`. The table gives
the score, the Elo difference with its 95% interval (colour-swapped pairs),
the average nodes per move and the nodes per second of the family's player
(from `tools/m3_engine_checks.py`'s speed positions, one round).

The stop rule of section 13: at 4x the score must be 30% or more (about
-150 Elo); below that the family's knobs are tuned first, and below 9% at
4x (about -400 Elo) the design questions are asked at once. The tool prints
the rule's verdict per family; it decides nothing by itself.

    cargo build --release -j 2 --examples          (in engine/)
    .venv/bin/python tools/m3_gate.py --families knowledge,mcts
    .venv/bin/python tools/m3_gate.py --families human --games 2 --clock 300   (smoke test)

Writes the table to standard output and, with --report, to that file
(Korean Markdown). Uses one thread per match unless --threads is given.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_ABMATCH = os.path.join(ROOT, "engine", "target", "release", "examples", "abmatch")
DEFAULT_OPENINGS = os.path.join(ROOT, "data", "openings-provisional.json")
FAMILIES = ["human", "knowledge", "mcts", "planner"]
SUMMARY = re.compile(
    r"games=(\d+)\s+\+(\d+) =(\d+) -(\d+)\s+score=([\d.]+)%\s+elo=([+-]?\d+) \[([+-]?\d+), ([+-]?\d+)\]"
    r"\s+draws=(\d+)%\s+avg plies=(\d+)\s+nodes/move A=([\d.]+) B=([\d.]+)"
)
FAMILY_KO = {"human": "인간형", "knowledge": "지식형", "mcts": "MCTS", "planner": "계획형", "alphabeta": "알파베타"}


def standard(family):
    return json.dumps({"family": family, "abilities": {"opening": 1}})


def run_match(args, family, mult):
    command = [
        args.abmatch,
        "--a", standard(family),
        "--b", standard("alphabeta"),
        "--games", str(args.games),
        "--clock", str(args.clock),
        "--mult-a", str(mult),
        "--mult-b", "1000",
        "--openings", args.openings,
        "--skip", str(args.skip),
        "--threads", str(args.threads),
    ]
    started = time.monotonic()
    done = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=args.timeout)
    seconds = time.monotonic() - started
    match = SUMMARY.search(done.stdout)
    if done.returncode != 0 or not match:
        raise SystemExit(f"abmatch failed for {family} x{mult / 1000:g}: {done.stderr[-500:]}{done.stdout[-500:]}")
    g = match.groups()
    return {
        "games": int(g[0]), "wins": int(g[1]), "draws": int(g[2]), "losses": int(g[3]),
        "score": float(g[4]), "elo": int(g[5]), "low": int(g[6]), "high": int(g[7]),
        "draw_rate": int(g[8]), "plies": int(g[9]), "nodes_a": float(g[10]), "nodes_b": float(g[11]),
        "seconds": seconds,
    }


def speed(args, family):
    """Median nodes per second of the family's standard player (one round
    of the speed positions of tools/m3_engine_checks.py), or None."""
    if args.no_speed:
        return None
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import m3_engine_checks as checks

    try:
        return checks.speed_round(args.engine, family, args.speed_nodes, f"gate-speed-{family}")
    except Exception as exc:  # a speed failure must not hide the match results
        print(f"warning: speed of {family}: {exc}", file=sys.stderr)
        return None


def verdict(score_4x):
    if score_4x >= 30.0:
        return "통과 (4배 득점률 30% 이상)"
    if score_4x >= 9.0:
        return "손잡이를 먼저 맞춤 (4배 9~30%)"
    return "곧바로 설계 질문 (4배 9% 미만)"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--families", default=",".join(FAMILIES))
    ap.add_argument("--games", type=int, default=40)
    ap.add_argument("--clock", type=int, default=2000, help="B of the node clock")
    ap.add_argument("--mults", default="1,4", help="budget factors of the family's player")
    ap.add_argument("--skip", type=int, default=0, help="first opening")
    ap.add_argument("--threads", type=int, default=1)
    ap.add_argument("--abmatch", default=DEFAULT_ABMATCH)
    ap.add_argument("--engine", default=os.path.join(ROOT, "engine", "target", "release", "cec-engine"))
    ap.add_argument("--openings", default=DEFAULT_OPENINGS)
    ap.add_argument("--speed-nodes", type=int, default=1_000_000)
    ap.add_argument("--no-speed", action="store_true")
    ap.add_argument("--timeout", type=float, default=36000.0)
    ap.add_argument("--report", default=None)
    args = ap.parse_args(argv)
    if not os.path.isfile(args.abmatch):
        raise SystemExit(f"{args.abmatch} not found: cargo build --release -j 2 --examples (in engine/)")
    if args.games % 2:
        raise SystemExit("--games must be even (colour-swapped pairs)")
    families = [f.strip() for f in args.families.split(",") if f.strip()]
    mults = [int(round(float(m) * 1000)) for m in args.mults.split(",") if m.strip()]
    rows = []
    verdicts = []
    for family in families:
        results = {m: run_match(args, family, m) for m in mults}
        nps = speed(args, family)
        for m in mults:
            r = results[m]
            rows.append(
                (
                    f"{FAMILY_KO.get(family, family)} ({family})",
                    f"{m / 1000:g}배",
                    r["games"],
                    f"+{r['wins']} ={r['draws']} -{r['losses']}",
                    f"{r['score']:.1f}%",
                    f"{r['elo']:+d} [{r['low']:+d}, {r['high']:+d}]",
                    f"{r['nodes_a']:,.0f} / {r['nodes_b']:,.0f}",
                    "-" if nps is None else f"{nps:,.0f}",
                    f"{r['seconds']:.0f}",
                )
            )
        if 4000 in results:
            verdicts.append((family, results[4000]["score"], verdict(results[4000]["score"])))
    lines = [
        "# 마일스톤 3 판정 대국",
        "",
        f"- 노드 시계 B = {args.clock:,}(기본분 30B, 추가분 B/2), 가문 표준 선수 대 알파베타 표준 선수(1배), 대진마다 {args.games}판, "
        f"오프닝 `{os.path.relpath(args.openings, ROOT)}` {args.skip}번부터, `engine/examples/abmatch.rs`.",
        "- Elo의 대괄호는 색을 바꾼 두 판을 단위로 한 95% 구간입니다. 판정이 아니라 설계를 계속 밀고 갈지 정하는 작은 대국입니다(13절).",
        "",
        "| 가문 | 예산 | 판 수 | 승무패 | 득점률 | Elo [95% 구간] | 수당 노드 (가문 / 알파베타) | 초당 노드 | 초 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    lines += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    lines += [""]
    for family, score, word in verdicts:
        lines.append(f"- {FAMILY_KO.get(family, family)}: 4배 득점률 {score:.1f}% → {word}")
    text = "\n".join(lines) + "\n"
    print(text)
    if args.report:
        with open(args.report, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
