#!/usr/bin/env python3
"""Generates the centipawn -> Q table of `engine/src/family/common/scale.rs`.

    python3 tools/gen_mcts_tables.py           # rewrite the table in the source
    python3 tools/gen_mcts_tables.py --check   # exit 1 unless the source matches

Development tool. Only this script uses floating point; the engine reads
the integers it writes (docs/m3-families.md, section 7.2):

    L(x)   = 2 / (1 + 10^(-x / 400)) - 1
    CPQ[i] = round(Q_KNEE * L(i) / L(CP_KNEE)),  i = 0..=CP_KNEE

`--check` also verifies that the table (and the linear tail the engine adds
up to EVAL_LIMIT) is strictly increasing.
"""
import os
import re
import sys

Q_MAX = 1_000_000
Q_KNEE = 800_000
CP_KNEE = 1_000
EVAL_LIMIT = 20_000

SOURCE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "engine", "src", "family",
                      "common", "scale.rs")
BEGIN = "// BEGIN GENERATED CPQ (tools/gen_mcts_tables.py)\n"
END = "// END GENERATED CPQ\n"


def logistic(x):
    return 2.0 / (1.0 + 10.0 ** (-x / 400.0)) - 1.0


def table():
    top = logistic(CP_KNEE)
    return [round(Q_KNEE * logistic(i) / top) for i in range(CP_KNEE + 1)]


def render(values):
    lines = [BEGIN, "/// `cp_to_q` for 0..=CP_KNEE centipawns.\n", "#[rustfmt::skip]\n",
             f"pub const CPQ: [i32; {len(values)}] = [\n"]
    row = []
    for v in values:
        row.append(f"{v},")
        if len(row) == 12:
            lines.append("    " + " ".join(row) + "\n")
            row = []
    if row:
        lines.append("    " + " ".join(row) + "\n")
    lines.append("];\n")
    lines.append(END)
    return "".join(lines)


def tail(cp):
    return Q_KNEE + (cp - CP_KNEE) * (Q_MAX - Q_KNEE) // (EVAL_LIMIT - CP_KNEE)


def check_monotone(values):
    full = values + [tail(cp) for cp in range(CP_KNEE + 1, EVAL_LIMIT)] + [Q_MAX]
    bad = [i for i in range(len(full) - 1) if full[i + 1] <= full[i]]
    return bad


def main():
    values = table()
    assert values[0] == 0 and values[-1] == Q_KNEE
    bad = check_monotone(values)
    if bad:
        print(f"not strictly increasing at cp {bad[:10]}")
        return 1
    text = open(SOURCE).read()
    m = re.search(re.escape(BEGIN) + ".*?" + re.escape(END), text, re.S)
    if not m:
        print(f"markers not found in {SOURCE}")
        return 1
    new = text[:m.start()] + render(values) + text[m.end():]
    if "--check" in sys.argv:
        if new != text:
            print("the table in the source differs from the generated one")
            return 1
        print(f"ok: {len(values)} entries, strictly increasing up to {EVAL_LIMIT} cp")
        return 0
    if new != text:
        open(SOURCE, "w").write(new)
        print(f"wrote {len(values)} entries to {SOURCE}")
    else:
        print("unchanged")
    return 0


if __name__ == "__main__":
    sys.exit(main())
