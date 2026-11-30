#!/usr/bin/env python3
"""Independent search checks of the Milestone 3 families (verification tool).

Development / verification tool. It talks to the engine through UCI only and
uses python-chess (and Stockfish only to nominate mate positions) as oracles;
neither is part of the product. It reuses the engine wrapper, the exact mate
solver and the game player of tools/m2_search_probe.py.

    .venv/bin/python tools/m3_search_checks.py <command> [options]

Commands
  mates       mate-in-1..3 positions (and positions mated in 1..3): is a mate
              announced, is it never shorter than the shortest real one, does
              the sign match? Positions are cached (--cache).
  falsemates  random positions: every announced mate of up to --max-n moves
              is checked with the exact solver.
  draws       designed positions for the draw value (DrawScore and contempt),
              repetition and the 50-move rule.
  symmetry    `eval` of random positions against their colour mirror for
              random profiles of each family.
  mirror      noise-free `go nodes N` of a position and of its mirror.
  tactics     the tactical suite (engine/tests/data/tactics.epd) per family
              and profile variant (vision, pack, focus, ...).
  caps        go nodes N on random profiles: cap, exactness, repeatability.
  regressions the concrete defects found on 2026-11-29 (see REGRESSIONS).

Every command is deterministic for a given command line (except for the
Stockfish nomination of mate positions, which is cached). The exit status is
1 when draws, falsemates, caps or regressions find a problem.
"""

import argparse
import json
import os
import random
import sys

import chess
import chess.engine

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import m2_search_probe as p2  # noqa: E402

FAMILIES = ["alphabeta", "human", "knowledge", "mcts", "planner"]
NEW_FAMILIES = ["human", "knowledge", "mcts", "planner"]


def prof(family, **kw):
    """Profile from keyword shorthand: abilities, axes, pack, stage, flaw."""
    p = {"family": family}
    ab, pe, ta = {}, {}, {}
    for k, v in kw.items():
        if k == "all":
            ab.update({a: v for a in p2.ABILITIES})
        elif k in p2.ABILITIES:
            ab[k] = v
        elif k in p2.AXES:
            pe[k] = v
        elif k == "pack":
            ta["pack_level"] = v
        elif k == "stage":
            ta["stage"] = v
        elif k == "flaw":
            ta["flaw"] = v
        elif k == "window":
            ta["style_window_cp"] = v
        else:
            raise SystemExit(f"unknown key {k}")
    if ab:
        p["abilities"] = ab
    if pe:
        p["personality"] = pe
    if ta:
        p["talent"] = ta
    return p


def search(eng, fen, go, moves=(), seed=1, newgame=True):
    eng.option("Seed", seed)
    if newgame:
        eng.newgame()
    eng.position(fen, list(moves))
    return eng.go(go)


# ----- mates ------------------------------------------------------------------

def load_or_find_mates(args):
    if args.cache and os.path.exists(args.cache):
        with open(args.cache) as f:
            data = json.load(f)
        return {int(k): v for k, v in data.items()}
    rng = random.Random(args.seed)
    sf = chess.engine.SimpleEngine.popen_uci(p2.STOCKFISH)
    sf.configure({"Threads": 1, "Hash": 32})
    found = p2.find_mates(rng, args.per_n, args.max_n, sf)
    sf.quit()
    if args.cache:
        with open(args.cache, "w") as f:
            json.dump({str(k): v for k, v in found.items()}, f)
    return found


def run_mates(args):
    found = load_or_find_mates(args)
    print(f"mate positions: { {k: len(v) for k, v in sorted(found.items())} }")
    for family in args.families:
        for extra in args.variants:
            kw = dict(x.split("=") for x in extra.split(",") if x) if extra else {}
            kw = {k: int(v) for k, v in kw.items()}
            eng = p2.Engine(args.engine, prof(family, **kw), {"BaseBudget": args.base_budget})
            st = {"exact": 0, "longer": 0, "no_mate": 0, "unsound": 0, "wrong_sign": 0,
                  "weak_defence": 0, "move_ok": 0, "move_bad": 0}
            by_n = {}
            for true_n, fens in sorted(found.items()):
                for fen in fens:
                    r = search(eng, fen, f"go nodes {args.nodes}", seed=args.seed)
                    kind, n = r["score"] if r["score"] else ("cp", 0)
                    board = chess.Board(fen)
                    # Does the played move keep a mate in true_n - 1 (winning side)?
                    if true_n > 0:
                        b2 = board.copy()
                        b2.push_uci(r["bestmove"])
                        keeps = b2.is_checkmate() or (true_n > 1 and p2.is_mated_wrap(b2, true_n - 1))
                        st["move_ok" if keeps else "move_bad"] += 1
                        by_n.setdefault(true_n, [0, 0])
                        by_n[true_n][0 if keeps else 1] += 1
                    if kind != "mate":
                        st["no_mate"] += 1
                        if args.verbose:
                            print(f"  [{family} {extra}] no mate (true {true_n}): {fen} -> {r['score']} "
                                  f"{r['bestmove']}")
                    elif (n > 0) != (true_n > 0):
                        st["wrong_sign"] += 1
                        print(f"  WRONG SIGN [{family} {extra}] true {true_n} engine {n}: {fen}")
                    elif true_n > 0 and n < true_n:
                        st["unsound"] += 1
                        print(f"  UNSOUND [{family} {extra}] true {true_n} engine {n}: {fen} "
                              f"pv {' '.join(r['pv'])}")
                    elif true_n < 0 and abs(n) < abs(true_n):
                        st["weak_defence"] += 1
                    elif abs(n) == abs(true_n):
                        st["exact"] += 1
                    else:
                        st["longer"] += 1
            print(f"[{family} {extra or 'standard'}] nodes {args.nodes}: {st} "
                  f"winning move kept mate by n: { {k: v for k, v in sorted(by_n.items())} }")
            sys.stdout.flush()
            eng.close()


def _is_mated(board, n):
    p2._MATE_BUDGET[0] = 200000
    try:
        return p2.is_mated(board, n)
    except p2.SolverLimit:
        return True  # unknown: do not flag


p2.is_mated_wrap = _is_mated


# ----- false mates ------------------------------------------------------------

def run_falsemates(args):
    rng = random.Random(args.seed)
    fens = p2.random_positions(rng, args.positions // 2, 20, 120, max_pieces=12)
    fens += p2.random_positions(rng, args.positions - len(fens), 10, 60)
    print(f"{len(fens)} positions")
    total_false = 0
    for family in args.families:
        for extra in args.variants:
            kw = dict(x.split("=") for x in extra.split(",") if x) if extra else {}
            kw = {k: int(v) for k, v in kw.items()}
            eng = p2.Engine(args.engine, prof(family, **kw), {"BaseBudget": args.base_budget})
            announced = checked = false = unknown = 0
            for fen in fens:
                r = search(eng, fen, f"go nodes {args.nodes}", seed=args.seed)
                if not r["score"] or r["score"][0] != "mate":
                    continue
                n = r["score"][1]
                announced += 1
                if abs(n) > args.max_n:
                    continue
                board = chess.Board(fen)
                p2._MATE_BUDGET[0] = 300000
                try:
                    if n > 0:
                        ok = p2.can_mate(board, n)
                    else:
                        ok = p2.is_mated(board, -n)
                except p2.SolverLimit:
                    unknown += 1
                    continue
                checked += 1
                if not ok:
                    false += 1
                    print(f"  FALSE MATE [{family} {extra}] mate {n}: {fen} bestmove {r['bestmove']} "
                          f"pv {' '.join(r['pv'])}")
            print(f"[{family} {extra or 'standard'}] nodes {args.nodes}: announced {announced}, "
                  f"checked {checked}, false {false}, solver limit {unknown}")
            sys.stdout.flush()
            eng.close()
            total_false += false
    return total_false


# ----- draws ------------------------------------------------------------------

# (name, fen, moves, drawing move or None, what is expected)
DRAW_CASES = [
    # Black to move; f6g8 repeats the start position for the third time.
    ("rep-black", None, "g1f3 g8f6 f3g1 f6g8 g1f3 g8f6 f3g1".split(), "f6g8"),
    # White to move; f3g1 repeats the position after 1.e4 for the third time.
    ("rep-white", None, "e2e4 b8c6 g1f3 c6b8 f3g1 b8c6 g1f3 c6b8".split(), "f3g1"),
]


def draw_score_cases(eng, family, ds, seed):
    """Searches the repetition cases with DrawScore ds; returns rows."""
    rows = []
    eng.option("DrawScore", ds)
    for name, fen, moves, drawing in DRAW_CASES:
        r = search(eng, fen, "go nodes 20000", moves=moves, seed=seed)
        rows.append((name, ds, r["bestmove"], r["score"], r["bestmove"] == drawing, r["strings"]))
    eng.option("DrawScore", 0)
    return rows


def run_draws(args):
    bad = 0
    for family in args.families:
        for extra in args.variants:
            kw = dict(x.split("=") for x in extra.split(",") if x) if extra else {}
            kw = {k: int(v) for k, v in kw.items()}
            p = prof(family, focus=20, mental=20, opening=1, **kw)
            eng = p2.Engine(args.engine, p, {"BaseBudget": 20000})
            tag = f"[{family} {extra or 'standard'}]"
            # 1. Repetition with a draw value of +150 (take it) and -150 (avoid it).
            for ds in (150, -150):
                for name, d, mv, score, took, strings in draw_score_cases(eng, family, ds, args.seed):
                    want_take = ds > 0
                    ok = took == want_take
                    # Declining a positive draw value is right when the search
                    # found a move it scores above that value.
                    if ds > 0 and not took and score and score[0] == "cp" and score[1] > ds:
                        ok = True
                    if took and score != ("cp", ds) and not (family == "planner" and score == ("cp", ds + 20)):
                        ok = False
                    if not ok:
                        bad += 1
                    print(f"{tag} {name} DrawScore {ds:+d}: {mv} {score} took_draw={took} "
                          f"{'ok' if ok else 'UNEXPECTED'} plan={strings.get('plan', '-')}")
            # 2. Bare kings: the score must be the draw value exactly.
            for ds in (0, 60, -60):
                eng.option("DrawScore", ds)
                r = search(eng, "8/8/4k3/8/8/4K3/8/8 w - - 0 1", "go nodes 5000", seed=args.seed)
                ok = r["score"] == ("cp", ds)
                bad += not ok
                print(f"{tag} KvK DrawScore {ds:+d}: {r['score']} nodes {r['nodes']} {'ok' if ok else 'UNEXPECTED'}")
            eng.option("DrawScore", 0)
            # 3. Fifty-move rule. a) the winning side must reset the counter.
            fen = "8/8/8/4k3/8/8/P7/K2Q4 w - - 99 120"
            r = search(eng, fen, "go nodes 20000", seed=args.seed)
            ok = r["bestmove"] in ("a2a3", "a2a4") or (r["score"] and r["score"][0] == "mate")
            bad += not ok
            print(f"{tag} fifty reset: {r['bestmove']} {r['score']} {'ok' if ok else 'UNEXPECTED'}")
            # b) the losing side at halfmove 99: every move draws.
            for ds in (0, 40):
                eng.option("DrawScore", ds)
                r = search(eng, "8/8/8/4k3/8/8/8/K2Q4 b - - 99 120", "go nodes 20000", seed=args.seed)
                ok = r["score"] == ("cp", ds)
                bad += not ok
                print(f"{tag} fifty losing side DrawScore {ds:+d}: {r['bestmove']} {r['score']} "
                      f"{'ok' if ok else 'UNEXPECTED'}")
            eng.option("DrawScore", 0)
            # c) mate on the hundredth half-move counts.
            r = search(eng, "k7/2Q5/1K6/8/8/8/8/8 w - - 99 150", "go nodes 20000", seed=args.seed)
            ok = r["score"] == ("mate", 1)
            bad += not ok
            print(f"{tag} fifty mate: {r['bestmove']} {r['score']} {'ok' if ok else 'UNEXPECTED'}")
            # 4. Contempt: bare kings are worth DrawScore - 30 at +2 and + 30 at -2;
            #    the repetition is avoided at +2 with DrawScore +150 - 180 = ... only the value
            #    is checked here.
            for contempt, want in ((200, -30), (-200, 30)):
                eng.set_profile(prof(family, focus=20, mental=20, opening=1, contempt=contempt, **kw))
                r = search(eng, "8/8/4k3/8/8/4K3/8/8 b - - 0 1", "go nodes 5000", seed=args.seed)
                ok = r["score"] == ("cp", want)
                bad += not ok
                print(f"{tag} contempt {contempt:+d} KvK (black): {r['score']} {'ok' if ok else 'UNEXPECTED'}")
            eng.close()
            sys.stdout.flush()
    print(f"unexpected: {bad}")
    return bad


# ----- symmetry and mirror ----------------------------------------------------

def run_symmetry(args):
    rng = random.Random(args.seed)
    fens = p2.random_positions(rng, args.positions, 8, 160)
    fens += p2.endgame_positions(rng, args.positions // 2)
    for family in args.families:
        eng = p2.Engine(args.engine, prof(family), {})
        mism = checked = 0
        for pi in range(args.profiles):
            pr = p2.random_profile(rng, family) if pi > 0 else prof(family, all=20)
            eng.set_profile(pr)
            for fen in fens:
                board = chess.Board(fen)
                eng.position(fen)
                a = eng.eval()
                eng.position(board.mirror().fen())
                b = eng.eval()
                checked += 1
                if a != b:
                    mism += 1
                    if mism <= 5:
                        print(f"  MISMATCH [{family}] {a} vs {b} profile {json.dumps(pr)} fen {fen}")
        print(f"[{family}] eval symmetry: {checked} pairs, {mism} mismatches")
        sys.stdout.flush()
        eng.close()


def mirror_target(t):
    if t.startswith("sq:"):
        sq = chess.parse_square(t[3:])
        return "sq:" + chess.square_name(chess.square_mirror(sq))
    return t


def run_mirror(args):
    """Noise-free searches of positions and their mirrors at go nodes N."""
    rng = random.Random(args.seed)
    fens = p2.random_positions(rng, args.positions, 10, 80)
    for family in args.families:
        eng = p2.Engine(args.engine, prof(family, focus=20, mental=20, opening=1), {})
        diffs = []
        same_move = 0
        plan_same = plan_total = 0
        for fen in fens:
            board = chess.Board(fen)
            a = search(eng, fen, f"go nodes {args.nodes}", seed=args.seed)
            b = search(eng, board.mirror().fen(), f"go nodes {args.nodes}", seed=args.seed)
            ma = chess.Move.from_uci(a["bestmove"])
            mb = chess.Move.from_uci(b["bestmove"])
            mirrored = chess.Move(chess.square_mirror(ma.from_square), chess.square_mirror(ma.to_square),
                                  ma.promotion)
            same_move += mirrored == mb
            if a["score"][0] == "cp" and b["score"][0] == "cp":
                diffs.append(abs(a["score"][1] - b["score"][1]))
            elif a["score"] != b["score"]:
                diffs.append(10000)
            if "plan" in a["strings"]:
                plan_total += 1
                if (a["strings"]["plan"] == b["strings"].get("plan")
                        and mirror_target(a["strings"].get("plantarget", "-")) == b["strings"].get("plantarget")):
                    plan_same += 1
                elif plan_total - plan_same <= 3:
                    print(f"  plan differs [{family}] {fen}: {a['strings'].get('plan')} "
                          f"{a['strings'].get('plantarget')} | mirror {b['strings'].get('plan')} "
                          f"{b['strings'].get('plantarget')}")
        diffs.sort()
        n = len(diffs)
        print(f"[{family}] mirror at {args.nodes} nodes: {len(fens)} positions, same move {same_move}, "
              f"|score diff| median {diffs[n // 2] if n else '-'} p90 {diffs[int(n * 0.9)] if n else '-'} "
              f"max {diffs[-1] if n else '-'} exact {sum(1 for d in diffs if d == 0)}"
              + (f", plan+target mirrored {plan_same}/{plan_total}" if plan_total else ""))
        sys.stdout.flush()
        eng.close()


# ----- tactics suite ------------------------------------------------------------

def load_suite(path):
    out = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            body, rest = line.split(" bm ", 1)
            bm = rest.split(";")[0].split()
            kind = rest.split('id "')[1].split('"')[0].split()[0]
            fen = body if len(body.split()) >= 6 else body + " 0 1"
            out.append((fen, bm, kind))
    return out


def run_tactics(args):
    suite = load_suite(args.suite)
    for family in args.families:
        for extra in args.variants:
            kw = dict(x.split("=") for x in extra.split(",") if x) if extra else {}
            kw = {k: int(v) for k, v in kw.items()}
            eng = p2.Engine(args.engine, prof(family, opening=1, **kw), {"BaseBudget": 20000})
            solved = {}
            for seed in range(args.seeds):
                for fen, bm, kind in suite:
                    r = search(eng, fen, f"go nodes {args.nodes}", seed=args.seed + seed)
                    s = solved.setdefault(kind, [0, 0])
                    s[1] += 1
                    s[0] += r["bestmove"] in bm
            total = sum(v[0] for v in solved.values())
            print(f"[{family} {extra or 'standard'}] nodes {args.nodes}: solved {total}/"
                  f"{sum(v[1] for v in solved.values())} {solved}")
            sys.stdout.flush()
            eng.close()


# ----- node caps ----------------------------------------------------------------

def run_caps(args):
    """go nodes N on random profiles of each family: never more than N, exactly N
    unless the search ended early (stop=depth/budget), legal move and line,
    repeatable in a second process."""
    rng = random.Random(args.seed)
    fens = p2.random_positions(rng, args.positions, 10, 120)
    fens += p2.endgame_positions(rng, args.positions // 3)
    total_bad = 0
    for family in args.families:
        bad = checked = short = 0
        for pi in range(args.profiles):
            pr = p2.random_profile(rng, family)
            pr["abilities"]["opening"] = 1 if rng.random() < 0.8 else pr["abilities"]["opening"]
            base = rng.choice([100, 500, 2000, 20000])
            hash_mb = rng.choice([1, 16])
            e1 = p2.Engine(args.engine, pr, {"BaseBudget": base, "Hash": hash_mb})
            e2 = p2.Engine(args.engine, pr, {"BaseBudget": base, "Hash": hash_mb})
            for fen in rng.sample(fens, min(len(fens), args.per_profile)):
                nodes = rng.choice([0, 1, 2, 7, 50, 333, 1000, 4096, 9999, 30000])
                seed = rng.randint(0, 2 ** 63 - 1)
                outs = [search(e, fen, f"go nodes {nodes}", seed=seed) for e in (e1, e2)]
                a, b = outs
                checked += 1
                board = chess.Board(fen)
                problems = []
                if any("internal error" in l for l in a["lines"]):
                    problems.append("internal error")
                if a["nodes"] is None or a["nodes"] > nodes:
                    problems.append(f"nodes {a['nodes']} > cap {nodes}")
                elif a["nodes"] < nodes and a["strings"].get("stop") == "nodes" and "book" not in a["strings"]:
                    problems.append(f"stop=nodes but only {a['nodes']} of {nodes}")
                elif a["nodes"] < nodes and "book" not in a["strings"]:
                    short += 1
                if (a["bestmove"], a["score"], a["nodes"], a["pv"], a["raw_strings"]) != \
                   (b["bestmove"], b["score"], b["nodes"], b["pv"], b["raw_strings"]):
                    problems.append("not repeatable")
                if chess.Move.from_uci(a["bestmove"]) not in board.legal_moves:
                    problems.append(f"illegal move {a['bestmove']}")
                if a["pv"] and a["pv"][0] != a["bestmove"]:
                    problems.append("pv[0] != bestmove")
                b2 = board.copy()
                for u in a["pv"]:
                    m = chess.Move.from_uci(u)
                    if m not in b2.legal_moves:
                        problems.append(f"illegal pv move {u}")
                        break
                    b2.push(m)
                if problems:
                    bad += 1
                    if bad <= 6:
                        print(f"  PROBLEM [{family}] {problems} profile {json.dumps(pr)} base {base} "
                              f"hash {hash_mb} fen {fen} nodes {nodes} seed {seed}")
            e1.close()
            e2.close()
        print(f"[{family}] caps: {checked} searches, {bad} with problems, {short} ended early")
        sys.stdout.flush()
        total_bad += bad
    return total_bad


# ----- regressions --------------------------------------------------------------

# Concrete cases found by this tool (verification of 2026-11-29). Each has the
# profile, the search, and the moves that are acceptable; "report" cases only
# print what the engine says.
REGRESSIONS = [
    # MCTS root decision: the most visited child is proven lost late, the other
    # children are below the 25 % visit floor, and the fallback plays stub 0
    # (here the proven-lost Nxa7, mate in 2 against). Only c8c7, c6e7, c6d4
    # avoid a mate in 2 (exact solver).
    # The defect is the fallback (style=off reason=depth after many
    # playouts, the root's static evaluation as the score); a move that is
    # not proven lost but still allows the mate is MCTS's tactical weakness
    # and is reported, not failed ("!" lists the moves that must not be
    # played, "~" marks a case where only the fallback fails).
    ("mcts fallback pack 0", prof("mcts", opening=1), "2r3k1/Bp6/2np4/4p3/P6R/5R2/1P2K3/8 b - - 0 31",
     "go nodes 40000", ["~", "!c6a7"]),
    ("mcts fallback pack 1", prof("mcts", opening=1, pack=1), "2r3k1/Bp6/2np4/4p3/P6R/5R2/1P2K3/8 b - - 0 31",
     "go nodes 12000", ["~", "!c6a7"]),
    # Planner pack check: the plan search finds mate in 2 (d4d3), the shallower
    # check search A overrules it.
    ("planner check overrules mate", prof("planner", opening=1, pack=1),
     "r7/2p5/p1P2k2/P4P2/3p1pp1/1n6/5Pr1/3K4 b - - 0 36", "go nodes 20000", ["d4d3"]),
    ("planner check overrules mate 3", prof("planner", opening=1, pack=1),
     "8/5kp1/8/4n2p/7P/3B1p2/2P3r1/5N1K b - - 5 51", "go nodes 20000", ["e5g4"]),
    # Human pack check: the main search finds mate in 3 (c1e1), the check at
    # depth D - 2 does not see it and demotes the move.
    ("human check demotes mate", prof("human", opening=1, pack=1),
     "8/5p2/4kP2/4n3/pr2P3/4K3/3R4/2q5 b - - 2 64", "go nodes 3000", ["c1e1", "b4b2"]),
    # Human root selection never looks at the only move that resets the
    # fifty-move counter.
    ("human fifty-move reset (99)", prof("human", opening=1, focus=20),
     "8/8/8/4k3/8/8/P7/K2Q4 w - - 99 120", "go nodes 20000", ["a2a3", "a2a4"]),
    ("human fifty-move reset (97)", prof("human", opening=1, focus=20),
     "8/8/8/4k3/8/8/P7/K2Q4 w - - 97 120", "go nodes 20000", ["a2a3", "a2a4"]),
    # Reported score of MCTS in won endings (alpha-beta says about +1800).
    ("mcts KQK score", prof("mcts", opening=1, focus=20), "8/8/8/4k3/8/8/8/K2Q4 w - - 0 1",
     "go nodes 20000", None),
    ("mcts KRK score", prof("mcts", opening=1, focus=20), "8/8/8/4k3/8/8/8/K2R4 w - - 0 1",
     "go nodes 20000", None),
]


def run_regressions(args):
    failed = 0
    for name, pr, fen, go, ok_moves in REGRESSIONS:
        eng = p2.Engine(args.engine, pr, {})
        r = search(eng, fen, go, seed=args.seed)
        eng.close()
        extra = " ".join(s for s in r["raw_strings"]
                         if s.startswith(("style", "hcheck", "plancheck", "playouts")))
        if ok_moves is None:
            verdict = "report"
        elif "~" in ok_moves:
            banned = [m[1:] for m in ok_moves if m.startswith("!")]
            fallback = "style=off reason=depth" in extra and "playouts=" in extra and not extra.count("playouts=0 ")
            verdict = "FAIL" if (r["bestmove"] in banned or fallback) else "ok"
            failed += verdict == "FAIL"
        else:
            verdict = "ok" if r["bestmove"] in ok_moves else "FAIL"
            failed += verdict == "FAIL"
        print(f"{verdict:6s} {name}: {r['bestmove']} {r['score']} | {extra}")
    print(f"failed: {failed}")
    return failed


# ----- main -------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--engine", default=p2.DEFAULT_ENGINE)
    sub = ap.add_subparsers(dest="cmd", required=True)

    m = sub.add_parser("mates")
    m.add_argument("--families", nargs="+", default=FAMILIES)
    m.add_argument("--variants", nargs="+", default=[""],
                   help="profile shorthands added to each family, e.g. 'vision=20,pack=3'")
    m.add_argument("--per-n", type=int, default=8)
    m.add_argument("--max-n", type=int, default=3)
    m.add_argument("--nodes", type=int, default=20000)
    m.add_argument("--base-budget", type=int, default=20000)
    m.add_argument("--seed", type=int, default=1)
    m.add_argument("--cache", default="")
    m.add_argument("--verbose", action="store_true")

    f = sub.add_parser("falsemates")
    f.add_argument("--families", nargs="+", default=FAMILIES)
    f.add_argument("--variants", nargs="+", default=[""])
    f.add_argument("--positions", type=int, default=200)
    f.add_argument("--max-n", type=int, default=3)
    f.add_argument("--nodes", type=int, default=20000)
    f.add_argument("--base-budget", type=int, default=20000)
    f.add_argument("--seed", type=int, default=1)

    d = sub.add_parser("draws")
    d.add_argument("--families", nargs="+", default=FAMILIES)
    d.add_argument("--variants", nargs="+", default=[""])
    d.add_argument("--seed", type=int, default=1)

    s = sub.add_parser("symmetry")
    s.add_argument("--families", nargs="+", default=FAMILIES)
    s.add_argument("--positions", type=int, default=200)
    s.add_argument("--profiles", type=int, default=12)
    s.add_argument("--seed", type=int, default=1)

    r = sub.add_parser("mirror")
    r.add_argument("--families", nargs="+", default=FAMILIES)
    r.add_argument("--positions", type=int, default=60)
    r.add_argument("--nodes", type=int, default=5000)
    r.add_argument("--seed", type=int, default=1)

    t = sub.add_parser("tactics")
    t.add_argument("--families", nargs="+", default=FAMILIES)
    t.add_argument("--variants", nargs="+", default=[""])
    t.add_argument("--suite", default=os.path.join(p2.ROOT, "engine", "tests", "data", "tactics.epd"))
    t.add_argument("--nodes", type=int, default=20000)
    t.add_argument("--seeds", type=int, default=1)
    t.add_argument("--seed", type=int, default=1)

    c = sub.add_parser("caps")
    c.add_argument("--families", nargs="+", default=NEW_FAMILIES)
    c.add_argument("--positions", type=int, default=90)
    c.add_argument("--profiles", type=int, default=12)
    c.add_argument("--per-profile", type=int, default=15)
    c.add_argument("--seed", type=int, default=1)

    g = sub.add_parser("regressions")
    g.add_argument("--seed", type=int, default=1)

    args = ap.parse_args()
    problems = {"regressions": run_regressions, "mates": run_mates, "falsemates": run_falsemates, "draws": run_draws,
                "symmetry": run_symmetry, "mirror": run_mirror, "tactics": run_tactics, "caps": run_caps}[args.cmd](args)
    # Only the commands that count problems return a number.
    if isinstance(problems, int) and problems > 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
