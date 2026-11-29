#!/usr/bin/env python3
"""A misbehaving UCI engine for the runner tests.

It is a transparent proxy in front of a real cec-engine process that injects
exactly one fault at the N-th `go` command:

    crash      exit at once without answering
    hang       swallow the `go` and never answer
    illegal    answer with a move that is never legal
    overspend  report an absurd node count before `bestmove`
    nonodes    answer with `bestmove` only, without any info line
    book       answer the first N `go` commands like opening-book moves of
               the interface contract: "info string book=1 realnodes=<n>"
               followed by a last info line with "nodes 0"
    internal   print "info string internal error: ..." before an otherwise
               normal answer (an engine that caught a bug of its own)

With `--marker FILE` the fault happens only while FILE does not exist, and
FILE is created when the fault is injected: the first attempt of a game
fails and the replay runs clean.

    fake_engine.py --engine PATH --mode crash --at 3 [--marker FILE]
"""

import argparse
import os
import subprocess
import sys
import threading


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--engine", required=True)
    parser.add_argument("--mode", required=True, choices=("crash", "hang", "illegal", "overspend", "nonodes", "book", "internal", "none"))
    parser.add_argument("--at", type=int, default=1)
    parser.add_argument("--marker", default=None)
    args = parser.parse_args()

    armed = args.mode != "none"
    if args.marker and os.path.exists(args.marker):
        armed = False

    real = subprocess.Popen([args.engine], stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
    out = sys.stdout.buffer
    lock = threading.Lock()
    state = {"replace_bestmove": False, "inflate": False, "book": 0}
    held = []

    def emit(raw):
        with lock:
            out.write(raw)
            out.flush()

    def flush_book():
        # Rewrite the last info line of a held search as a book answer.
        last = None
        for index, line in enumerate(held):
            if line.startswith(b"info ") and not line.startswith(b"info string") and b" nodes " in line:
                last = index
        for index, line in enumerate(held):
            if index == last:
                words = line.split()
                spot = words.index(b"nodes")
                emit(b"info string book=1 realnodes=" + words[spot + 1] + b"\n")
                words[spot + 1] = b"0"
                line = b" ".join(words) + b"\n"
            emit(line)
        del held[:]

    def relay():
        for raw in real.stdout:
            if state["book"] > 0:
                held.append(raw)
                if raw.startswith(b"bestmove"):
                    state["book"] -= 1
                    try:
                        flush_book()
                    except (OSError, ValueError):
                        break
                continue
            if raw.startswith(b"bestmove"):
                if state["inflate"]:
                    state["inflate"] = False
                    emit(b"info depth 1 score cp 0 nodes 999999999999\n")
                if state["replace_bestmove"]:
                    state["replace_bestmove"] = False
                    raw = b"bestmove a1a1\n"
            try:
                emit(raw)
            except (OSError, ValueError):
                break

    thread = threading.Thread(target=relay, daemon=True)
    thread.start()

    go_count = 0
    for raw in sys.stdin.buffer:
        words = raw.split()
        if words and words[0] == b"go":
            go_count += 1
            if armed and args.mode == "book":
                if go_count <= args.at:
                    state["book"] += 1
            elif armed and go_count == args.at:
                armed = False
                if args.marker:
                    with open(args.marker, "w", encoding="utf-8") as handle:
                        handle.write("fault injected\n")
                if args.mode == "crash":
                    os._exit(7)
                if args.mode == "hang":
                    continue
                if args.mode == "nonodes":
                    emit(b"bestmove e2e4\n")
                    continue
                if args.mode == "internal":
                    emit(b"info string internal error: family returned no legal move; using fallback\n")
                if args.mode == "illegal":
                    state["replace_bestmove"] = True
                if args.mode == "overspend":
                    state["inflate"] = True
        try:
            real.stdin.write(raw)
            real.stdin.flush()
        except (OSError, ValueError):
            break
        if words and words[0] == b"quit":
            break
    try:
        real.stdin.close()
    except (OSError, ValueError):
        pass
    try:
        real.wait(timeout=5)
    except subprocess.TimeoutExpired:
        real.kill()
    thread.join(timeout=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
