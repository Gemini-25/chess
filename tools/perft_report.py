#!/usr/bin/env python3
"""perft verification report generator (Milestone 1).

Drives the release build of `cec-engine` through its UCI `perft` extension
for the six standard Chess Programming Wiki positions and writes a Korean
Markdown report with expected / measured node counts, timings and build
information. Standard library only.

Usage:
    python tools/perft_report.py --date 2026-11-29
        [--engine engine/target/release/cec-engine]
        [--out reports/m1-perft.md]
        [--oracle]      # additionally cross-check small entries with python-chess

Exit status: 0 when every measured count matches, 1 otherwise.
"""

import argparse
import os
import platform
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXE = "cec-engine.exe" if os.name == "nt" else "cec-engine"
DEFAULT_ENGINE = os.path.join(ROOT, "engine", "target", "release", EXE)
DEFAULT_OUT = os.path.join(ROOT, "reports", "m1-perft.md")

# (name, FEN, expected perft counts for depth 1, 2, 3, ...)
POSITIONS = [
    ("1 (시작 위치)", "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
     [20, 400, 8902, 197281, 4865609, 119060324]),
    ("2 (Kiwipete)", "r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq - 0 1",
     [48, 2039, 97862, 4085603, 193690690]),
    ("3", "8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - - 0 1",
     [14, 191, 2812, 43238, 674624, 11030083]),
    ("4", "r3k2r/Pppp1ppp/1b3nbN/nP6/BBP1P3/q4N2/Pp1P2PP/R2Q1RK1 w kq - 0 1",
     [6, 264, 9467, 422333, 15833292]),
    ("5", "rnbq1k1r/pp1Pbppp/2p5/8/2B5/8/PPP1NnPP/RNBQK2R w KQ - 1 8",
     [44, 1486, 62379, 2103487, 89941194]),
    ("6", "r4rk1/1pp1qppp/p1np1n2/2b1p1B1/2B1P1b1/P1NP1N2/1PP1QPPP/R4RK1 w - - 0 10",
     [46, 2079, 89890, 3894594, 164075551]),
]

# Requirement of Milestone 1: start position, depth 6, single thread.
STARTPOS_D6_LIMIT_SECONDS = 5.0
# python-chess is slow; only entries up to this many nodes are cross-checked.
ORACLE_NODE_LIMIT = 500_000


class Engine:
    def __init__(self, path):
        self.proc = subprocess.Popen(
            [path], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1
        )

    def send(self, line):
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()

    def read_until(self, prefix):
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise RuntimeError("engine closed its output unexpectedly")
            line = line.rstrip("\r\n")
            if line.startswith(prefix):
                return line

    def name(self):
        self.send("uci")
        name = "?"
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise RuntimeError("engine closed its output unexpectedly")
            line = line.rstrip("\r\n")
            if line.startswith("id name "):
                name = line[len("id name "):]
            if line == "uciok":
                return name

    def perft(self, fen, depth):
        self.send("position fen " + fen)
        # Make sure the position command is finished before the clock starts.
        self.send("isready")
        self.read_until("readyok")
        start = time.perf_counter()
        self.send("perft %d" % depth)
        line = self.read_until("Nodes searched:")
        seconds = time.perf_counter() - start
        return int(line.split(":")[1]), seconds

    def close(self):
        try:
            self.send("quit")
            self.proc.wait(timeout=10)
        except Exception:
            self.proc.kill()


def rustc_version():
    try:
        out = subprocess.run(["rustc", "--version"], capture_output=True, text=True, timeout=30)
        if out.returncode == 0:
            return out.stdout.strip()
    except Exception:
        pass
    return "알 수 없음 (rustc 를 찾지 못함)"


def oracle_perft(board, depth):
    if depth == 0:
        return 1
    if depth == 1:
        return board.legal_moves.count()
    total = 0
    for move in board.legal_moves:
        board.push(move)
        total += oracle_perft(board, depth - 1)
        board.pop()
    return total


def oracle_check():
    """Cross-checks the expected numbers of small entries with python-chess."""
    import chess  # development-time oracle only

    checked = 0
    problems = []
    for name, fen, counts in POSITIONS:
        for i, expected in enumerate(counts):
            if expected > ORACLE_NODE_LIMIT:
                continue
            got = oracle_perft(chess.Board(fen), i + 1)
            checked += 1
            if got != expected:
                problems.append((name, i + 1, expected, got))
    return chess.__version__, checked, problems


def fmt_int(n):
    return format(n, ",")


def main():
    ap = argparse.ArgumentParser(description="perft report for cec-engine (Korean Markdown)")
    ap.add_argument("--date", required=True, help="report date, e.g. 2026-11-29")
    ap.add_argument("--engine", default=DEFAULT_ENGINE, help="path to the release binary")
    ap.add_argument("--out", default=DEFAULT_OUT, help="output Markdown file")
    ap.add_argument("--oracle", action="store_true",
                    help="cross-check small expected values with python-chess (needs the dev venv)")
    args = ap.parse_args()

    # The progress lines are Korean; do not die on consoles with a legacy code page.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    if not os.path.isfile(args.engine):
        sys.exit("engine binary not found: %s (run 'cargo build --release' in engine/)" % args.engine)

    engine = Engine(args.engine)
    rows = []
    try:
        engine_name = engine.name()
        for name, fen, counts in POSITIONS:
            for i, expected in enumerate(counts):
                depth = i + 1
                measured, seconds = engine.perft(fen, depth)
                rows.append((name, depth, expected, measured, seconds))
                print("위치 %s 깊이 %d: %s (%s, %.3f초)" % (
                    name, depth, fmt_int(measured), "O" if measured == expected else "X", seconds))
    finally:
        engine.close()

    oracle = None
    if args.oracle:
        oracle = oracle_check()

    total = len(rows)
    matched = sum(1 for r in rows if r[2] == r[3])
    start_d6 = next(r for r in rows if r[0].startswith("1 ") and r[1] == 6)
    start_ok = start_d6[2] == start_d6[3] and start_d6[4] < STARTPOS_D6_LIMIT_SECONDS
    total_nodes = sum(r[3] for r in rows)
    total_seconds = sum(r[4] for r in rows)

    rel_engine = os.path.relpath(args.engine, ROOT).replace(os.sep, "/")
    lines = []
    lines.append("# 마일스톤 1 perft 검증 보고서")
    lines.append("")
    lines.append("이 문서는 `tools/perft_report.py` 가 릴리스 빌드 엔진을 직접 실행해 자동으로 만든 것입니다.")
    lines.append("")
    lines.append("## 빌드 및 실행 정보")
    lines.append("")
    lines.append("- 보고 날짜: %s" % args.date)
    lines.append("- 엔진: %s (`%s`)" % (engine_name, rel_engine))
    lines.append("- 컴파일러: %s" % rustc_version())
    lines.append("- 빌드 프로필: release (opt-level 3, LTO fat, codegen-units 1, overflow-checks 켬)")
    lines.append("- 실행 환경: %s %s, 논리 CPU %s개 (perft 는 단일 스레드로 실행)" % (
        platform.system(), platform.machine(), os.cpu_count()))
    lines.append("- 측정 방법: 엔진 프로세스 하나에 UCI 확장 명령 `perft N` 을 보내고, "
                 "명령 전송부터 `Nodes searched:` 줄 수신까지의 벽시계 시간을 잽니다. "
                 "마지막 수에서는 수를 두지 않고 합법 수의 개수만 세는 벌크 카운팅을 씁니다. "
                 "초당 노드 수는 측정값(리프 노드 수)을 시간으로 나눈 값입니다.")
    lines.append("- 기댓값 출처: Chess Programming Wiki 의 표준 perft 위치 6개")
    if oracle is not None:
        version, checked, problems = oracle
        if problems:
            lines.append("- python-chess %s 교차 검증: 기댓값 %d개 중 **%d개 불일치**" % (
                version, checked, len(problems)))
            for name, depth, expected, got in problems:
                lines.append("  - 위치 %s 깊이 %d: 문서 기댓값 %s, python-chess %s" % (
                    name, depth, fmt_int(expected), fmt_int(got)))
        else:
            lines.append("- python-chess %s 교차 검증: 노드 수 %s 이하인 기댓값 %d개가 모두 python-chess 결과와 일치" % (
                version, fmt_int(ORACLE_NODE_LIMIT), checked))
    lines.append("")
    lines.append("## 요약")
    lines.append("")
    lines.append("- 전체 %d개 항목 중 %d개 일치, %d개 불일치" % (total, matched, total - matched))
    lines.append("- 시작 위치 깊이 6: %s 노드, %.3f초 (요구 조건 %.0f초 미만: %s)" % (
        fmt_int(start_d6[3]), start_d6[4], STARTPOS_D6_LIMIT_SECONDS,
        "충족" if start_ok else "미충족"))
    lines.append("- 전체 합계: %s 노드, %.3f초" % (fmt_int(total_nodes), total_seconds))
    lines.append("")
    lines.append("## 결과 표")
    lines.append("")
    lines.append("일치 열의 O 는 측정값이 기댓값과 같다는 뜻이고, X 는 다르다는 뜻입니다. "
                 "얕은 깊이의 시간과 초당 노드 수는 파이프 입출력 시간이 대부분이라 성능 지표로는 의미가 없습니다.")
    lines.append("")
    lines.append("| 위치 | 깊이 | 기댓값 | 측정값 | 일치 | 시간(초) | 초당 노드 수 |")
    lines.append("|---|---:|---:|---:|:---:|---:|---:|")
    for name, depth, expected, measured, seconds in rows:
        nps = int(measured / seconds) if seconds > 0 else 0
        lines.append("| %s | %d | %s | %s | %s | %.3f | %s |" % (
            name, depth, fmt_int(expected), fmt_int(measured),
            "O" if expected == measured else "X", seconds, fmt_int(nps)))
    lines.append("")
    lines.append("## 위치 목록")
    lines.append("")
    for name, fen, _ in POSITIONS:
        lines.append("- 위치 %s: `%s`" % (name, fen))
    lines.append("")
    lines.append("## 다시 만드는 방법")
    lines.append("")
    lines.append("```")
    lines.append("cd engine && cargo build --release && cd ..")
    lines.append("python tools/perft_report.py --date %s" % args.date)
    lines.append("```")
    lines.append("")
    lines.append("python-chess 교차 검증까지 하려면 개발용 가상환경에서 `--oracle` 옵션을 붙입니다 "
                 "(`.venv/bin/python tools/perft_report.py --date %s --oracle`)." % args.date)
    lines.append("")

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines))
    print("보고서 저장: %s (%d/%d 일치)" % (args.out, matched, total))
    bad_oracle = oracle is not None and bool(oracle[2])
    return 0 if matched == total and not bad_oracle else 1


if __name__ == "__main__":
    sys.exit(main())
