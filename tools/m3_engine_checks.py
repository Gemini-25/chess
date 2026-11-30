#!/usr/bin/env python3
"""Milestone 3 engine checks: robustness, determinism and node accounting
of every engine family (alphabeta, human, knowledge, mcts, planner),
through plain UCI only.

Development tool. It reuses the process and report plumbing of
`tools/m2_engine_checks.py` and runs every section once per family. It
needs python-chess (legality oracle, game ends, short mate proofs) and the
release binary of the engine:

    .venv/bin/python tools/m3_engine_checks.py                      # everything
    .venv/bin/python tools/m3_engine_checks.py --only nodes,clock --families mcts,planner
    .venv/bin/python tools/m3_engine_checks.py --only compat --old-engine <binary of the M2 commit>

A complete run (all sections, all five families, defaults) takes about
five minutes on one core; the compat section needs `--old-engine`.
Every section draws its cases from `--seed` (and the family name), so a
failure can be repeated; each failure line carries the options, the
profile, the position and the go command that produced it. At most
`--jobs` engine processes search at the same time.

Sections (see `SECTIONS` at the bottom):

    nodes      go nodes 0..6000 (with and without searchmoves): node count
               <= N (== N unless the tree ended), legal bestmove and PV,
               the info-line contract of the family (keys, order, counts),
               short mates checked by python-chess
    clock      node-clock budgets (0 and 1 node included): node count <=
               the allowance formula, full use, single reply <= 1/4
    repeat     identical output for identical (profile, seed, budget): two
               fresh processes, after ucinewgame, after unrelated work of
               another family, with the options set in another order
    referee    a referee profile of any family answers exactly like the
               alpha-beta referee (except the family line) and ignores
               Seed, DrawScore, abilities, personality, earlier searches
    seed       the seed changes play only when noise is on
    talent     stage-0 talent block changes nothing; awakened == all-20 twin
               (except the flaw); calc/diligence/name/unknown keys inert;
               missing members are the documented defaults; clamping
    book       opening-knowledge moves: nodes 0, book line, 8 x B cap, the
               same move as the alpha-beta book of the same profile
    hash       Hash 1, 16 and 64 give the same play at small BaseBudget
               (tables smaller than Hash; caches must not change results)
    malformed  broken profiles, family switches and hostile option values
    weird      rare material: search, eval and eval trace; eval of human,
               mcts and planner equals the alpha-beta eval
    fenfuzz    random material on random squares
    colours    MCTS without the pack: one process searching both colours of
               a game (go nodes, mental 20) equals one process per colour
    deep       league-size budgets (the B of config/league.toml): caps, full use, two fresh
               processes agree (MCTS with a full tree included)
    big        narrow, check-rich and many-queen positions at 1-2 million nodes
    mctspack   share of the MCTS pack verification (root 1/4, tree 50% cap):
               verifynodes <= 80% of the nodes, playouts finish at >= 10k nodes
    stop       stop / isready during searches, wall-clock searches end in time
    eof        piped scripts without quit end, are cut at 2^20 nodes and
               print the same output every run; quit during a search
    selfplay   random-profile games of mixed families on the node clock,
               with full bookkeeping, plan-line invariants and replays in
               fresh processes
    compat     alphabeta and baseline output identical to an older binary
               (--old-engine), baseline also against --m1-engine

Sections that run only when named with --only (docs/m3-families.md 11.2):

    identical  the alpha-beta identity gate: compat against --ref-engine
               (--quick: a third of the profiles)
    speed      nodes per second of each family (ten middlegames, go nodes
               --speed-nodes, --speed-rounds rounds); alpha-beta against
               --ref-engine must keep 98% unless the machine is busy
    memory     peak memory (VmHWM) of MCTS at Hash 16 after go nodes
               --memory-nodes, and of the planner with the pack
    convert    won K+Q v K and K+R v K endings (10 each) played out without
               adjudication: a diagnostic for every family (decision 8; the
               acceptance test under league adjudication is
               tools/m3_convert.py)
    families   the common bundle (nodes, clock, repeat, book, referee, seed,
               talent, stop) for every family in --families

The exit code is 0 when no check failed.
"""

import argparse
import hashlib
import json
import os
import random
import re
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import chess

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import m2_engine_checks as m2  # noqa: E402
from m2_engine_checks import (  # noqa: E402
    ABILITIES, AXES, BOOK_FACTOR, FLAWS, GROUPS, SPECIAL_FENS, STYLE_WINDOW_BY_STAGE, TERMINAL_FENS, WEIRD_FENS,
    EngineProblem, Report, Search, allowance, board_of, book_moves, clocked_script, effective, first_diff, game_line,
    pos_text, random_fen, random_positions, repro, run_script, same,
)

ROOT = m2.ROOT
DEFAULT_ENGINE = m2.DEFAULT_ENGINE
FAMILIES = ["alphabeta", "human", "knowledge", "mcts", "planner"]
PLANS = ["kingside_attack", "queenside_advance", "central_break", "weak_pawn", "open_file", "trade_down",
         "outpost", "consolidate"]
ROOT_VERIFY_DEPTH = [0, 2, 3, 4]

# info-string lines by first key, in output order, with their other keys.
LINE_KEYS = [
    ("family", set()),
    ("tilt", set()),
    ("stop", set()),
    ("style", {"window", "candidates", "depth", "best", "bestcp", "reason"}),
    ("hsel", {"hroot"}),
    ("hcheck", {"hchecknodes", "hfrom", "hcheckdepth"}),
    ("evalnodes", set()),
    ("playouts", {"treenodes", "walknodes", "treebytes", "treefull"}),
    ("verifynodes", {"rootverify"}),
    ("plan", {"plantarget", "planage", "planchange", "planfit"}),
    ("plancheck", {"oppplan"}),
    ("book", {"realnodes"}),
    ("qnodes", set()),
    ("stylenodes", set()),
]
LINE_ORDER = [k for k, _ in LINE_KEYS]
LINE_MORE = dict(LINE_KEYS)



def league_base_budget():
    """B of the league (config/league.toml [budget] base_budget); 30,000 if
    the file cannot be read."""
    try:
        import tomllib

        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "config", "league.toml"), "rb") as handle:
            return int(tomllib.load(handle)["budget"]["base_budget"])
    except (OSError, KeyError, ValueError, ImportError):
        return 30000

def fseed(args, family, k):
    """Per-family generator seed: a failure of one family is repeated with
    `--families <that family>`."""
    return args.seed * 1000 + 97 * (FAMILIES.index(family) + 1 if family in FAMILIES else 0) + k


MEMORY_FACTOR = [16, 21, 29, 38, 51, 69, 92, 123, 165, 221, 296, 397, 531, 711, 952, 1275, 1707, 2285, 3059, 4096]


def table_entries(memory, base, hash_mb):
    """engine/src/family/common/setup.rs `table_entries`."""
    wanted = base * MEMORY_FACTOR[max(1, min(20, memory)) - 1] // 1024
    return max(16, min(wanted, hash_mb * 2**20 // 16))


def fam_profile(rng, family, **kw):
    p = m2.rand_profile(rng, **kw)
    p["family"] = family
    return p


def with_family(profile, family):
    p = json.loads(json.dumps(profile))
    p["family"] = family
    return p


def fresh(path, tag="e"):
    return m2.fresh(path, tag)


def strip_lines(s, prefixes):
    """The normalized output of a search without the lines that start
    with one of `prefixes`."""
    return [l for l in s.norm if not any(l.startswith(p) for p in prefixes)]


# --------------------------------------------------------------------------
# Short mate proofs with python-chess
# --------------------------------------------------------------------------


def mates_within(board, n):
    """The side to move can force mate within n moves."""
    for m in list(board.legal_moves):
        board.push(m)
        try:
            if board.is_checkmate():
                return True
            if n > 1 and defender_mated_within(board, n - 1):
                return True
        finally:
            board.pop()
    return False


def defender_mated_within(board, n, only=None):
    """Whatever the side to move plays (among `only`, UCI strings, when
    given), the opponent mates within n moves."""
    replies = list(board.legal_moves)
    if only:
        replies = [r for r in replies if r.uci() in only]
    if not replies:
        return board.is_checkmate()
    for r in replies:
        board.push(r)
        try:
            if not mates_within(board, n):
                return False
        finally:
            board.pop()
    return True


def check_mate_claim(rep, s, board, chk, only=None):
    """The final score is the score of the move played (contract section
    8), so a reported mate is checked on that move: `mate n` (n = 1, 2):
    after bestmove the side to move mates within n moves; `mate -n`
    (n = 1, 2): after bestmove the opponent mates within n moves."""
    if s.score is None or s.score[0] != "mate" or s.bestmove is None:
        return
    n = s.score[1]
    b = board.copy()
    try:
        b.push_uci(s.bestmove)
    except ValueError:
        return
    if 0 < n <= 2:
        ok = b.is_checkmate() or (n == 2 and defender_mated_within(b, 1))
        chk(ok, f"reported mate {n} does not exist (python-chess)", f"bestmove {s.bestmove} pv {s.pv}")
        if ok:
            rep.seen(f"mate {n} verified")
    elif -2 <= n < 0:
        ok = (not b.is_game_over()) and mates_within(b, -n)
        chk(ok, f"reported mate {n} for the move played does not exist (python-chess)",
            f"bestmove {s.bestmove} pv {s.pv}")
        if ok:
            rep.seen(f"mate {n} verified")
    if n < 0 and len(s.pv) == -2 * n:
        b = board.copy()
        try:
            for u in s.pv:
                b.push_uci(u)
            chk(b.is_checkmate(), "pv of the reported mate against does not end in checkmate", f"pv {s.pv}")
        except ValueError:
            pass
    if n > 0 and len(s.pv) == 2 * n - 1:
        b = board.copy()
        try:
            for u in s.pv:
                b.push_uci(u)
            chk(b.is_checkmate(), "pv of the reported mate does not end in checkmate", f"pv {s.pv}")
        except ValueError:
            pass


# --------------------------------------------------------------------------
# The structural check of one search answer, for every family
# --------------------------------------------------------------------------


def string_lines(s):
    """(first key, {key: value}) of every key=value info-string line."""
    out = []
    for text in s.notes:
        toks = text.split()
        if not toks or "=" not in toks[0]:
            continue
        if text.startswith("go:") or text.startswith("profile"):
            continue
        kv = {}
        for tok in toks:
            if "=" in tok:
                k, v = tok.split("=", 1)
                kv[k] = v
        out.append((toks[0].split("=", 1)[0], kv))
    return out


def expected_family_lines(family, pack, book, referee):
    if referee:
        return []
    if family == "human":
        return [] if book else ["hsel"] + (["hcheck"] if pack >= 1 else [])
    if family == "knowledge":
        return [] if book else ["evalnodes"]
    if family == "mcts":
        return [] if book else ["playouts"] + (["verifynodes"] if pack >= 1 else [])
    if family == "planner":
        return ["plan"] + (["plancheck"] if pack >= 1 and not book else [])
    return []


def as_int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def check_lines(rep, s, board, legal, profile, chk, searchmoves=None, base=None, hash_mb=16):
    """The info-line contract of docs/engine-interface.md sections 6, 16-19."""
    family = profile.get("family", "baseline")
    eff = effective(profile)
    lines = string_lines(s)
    firsts = [f for f, _ in lines]
    if not legal:
        chk(firsts == ["family"], "no legal move: lines other than the family line", f"{s.notes}")
        return
    want = ["family"]
    if "tilt" in firsts:
        want.append("tilt")
    want.append("stop")
    if not eff["referee"]:
        want.append("style")
    want += expected_family_lines(family, eff["pack"], s.book, eff["referee"])
    if s.book:
        want.append("book")
    else:
        want.append("qnodes")
        if not eff["referee"]:
            want.append("stylenodes")
    chk(firsts == want, "info-string lines differ from the contract (keys or order)",
        f"got {firsts} expected {want} :: {s.notes}")
    seen = set()
    for first, kv in lines:
        keys = set(kv)
        if first in LINE_MORE:
            allowed = LINE_MORE[first] | {first}
            chk(keys <= allowed, "unknown key on an info-string line", f"{first}: {sorted(keys - allowed)}")
        dup = keys & seen
        chk(not dup, "key appears twice in one move", f"{sorted(dup)} :: {s.notes}")
        seen |= keys
    st = s.strings
    nodes = s.nodes if s.nodes is not None else 0
    if s.book or eff["referee"]:
        if family == "planner" and not eff["referee"]:
            check_plan_line(rep, st, chk)
        return
    if family == "human":
        m = re.fullmatch(r"(\d+)/(\d+)", st.get("hroot", ""))
        chk(m is not None and as_int(st.get("hsel")) is not None, "human: malformed hsel/hroot", f"{s.notes}")
        if m:
            r, l = int(m.group(1)), int(m.group(2))
            chk(l == len(legal), "human: hroot legal-move count is wrong", f"hroot={st.get('hroot')} legal {len(legal)}")
            chk(1 <= r <= l, "human: hroot root-move count out of range", f"hroot={st.get('hroot')}")
            only = [x for x in dict.fromkeys(searchmoves or []) if x in legal]
            if only:
                chk(r == len(only), "human: hroot under searchmoves is not the number of listed moves",
                    f"hroot={st.get('hroot')} list {only}")
        if eff["pack"] >= 1:
            hc = st.get("hcheck")
            hn = as_int(st.get("hchecknodes"))
            chk(hc in ("ok", "demoted") and hn is not None and as_int(st.get("hcheckdepth")) is not None,
                "human: malformed hcheck line", f"{s.notes}")
            if hn is not None:
                chk(hn <= nodes, "human: hchecknodes above the node count", f"{s.notes} {s.final}")
            if hc == "ok":
                chk(st.get("hfrom") == "-", "human: hcheck=ok but hfrom is a move", f"{s.notes}")
            elif hc == "demoted":
                chk(st.get("hfrom") in legal, "human: hcheck=demoted without a legal hfrom", f"{s.notes}")
                rep.seen("human demoted")
            if len(legal) == 1:
                chk(hc == "ok" and hn == 0 and st.get("hfrom") == "-" and st.get("hcheckdepth") == "0",
                    "human: single legal move but the check ran", f"{s.notes}")
    elif family == "knowledge":
        en = as_int(st.get("evalnodes"))
        chk(en is not None and en <= nodes, "knowledge: evalnodes missing or above the node count",
            f"{s.notes} {s.final}")
    elif family == "mcts":
        vals = {k: as_int(st.get(k)) for k in ("playouts", "treenodes", "walknodes", "treebytes", "treefull")}
        chk(all(v is not None for v in vals.values()), "mcts: malformed playouts line", f"{s.notes}")
        if all(v is not None for v in vals.values()):
            q = as_int(st.get("qnodes")) or 0
            w = vals["walknodes"]
            chk(vals["treefull"] in (0, 1), "mcts: treefull is not 0/1", f"{s.notes}")
            chk(vals["playouts"] <= w, "mcts: more playouts than walk nodes", f"{s.notes}")
            chk(vals["treenodes"] >= 1, "mcts: empty tree", f"{s.notes}")
            if base is not None:
                entries = table_entries(eff["memory"], base, hash_mb)
                chk(vals["treenodes"] <= 8 * entries, "mcts: more tree nodes than 8 x table_entries",
                    f"treenodes {vals['treenodes']} entries {entries} :: {s.notes}")
            chk(vals["treebytes"] <= 4 * hash_mb * 2**20, "mcts: tree bytes above 4 x Hash", f"{s.notes}")
            if vals["treefull"] == 1 and base is not None:
                rep.seen("mcts tree full")
            chk(st.get("stylenodes") == "0", "mcts: stylenodes is not 0", f"{s.notes}")
            # No finished playout and no root child in the tree: the fallback
            # move (docs/m3-families.md 7.8). Without the pack a root child
            # only enters through a playout. With the pack a finished root
            # verification round gives every root child a first visit, and an
            # unfinished first round (`rootverify=0`) gives one to the children
            # it reached (their quiescence value), so the fallback needs
            # `rootverify=0` and no tree node besides the root.
            no_root_child = eff["pack"] == 0 or (st.get("rootverify") == "0" and vals["treenodes"] == 1)
            if vals["playouts"] == 0 and len(legal) > 1 and no_root_child:
                chk(st.get("style") == "off" and st.get("reason") in ("depth", "forced"),
                    "mcts: no finished playout but not style=off reason=depth", f"{s.notes}")
            if vals["playouts"] == 0 and eff["pack"] >= 1 and st.get("rootverify") != "0":
                rep.seen("mcts move from the root verification alone")
            if vals["playouts"] == 0 and eff["pack"] >= 1 and st.get("rootverify") == "0" and vals["treenodes"] > 1:
                rep.seen("mcts move from an unfinished first root verification round")
            if vals["playouts"] < 64:
                chk(st.get("style") == "off", "mcts: style choice with fewer than 64 playouts", f"{s.notes}")
            if eff["pack"] == 0:
                chk(w + q == nodes, "mcts: nodes != walknodes + qnodes without the pack",
                    f"walk {w} q {q} nodes {nodes} :: {s.notes}")
            else:
                v = as_int(st.get("verifynodes"))
                rv = as_int(st.get("rootverify"))
                chk(v is not None and rv is not None, "mcts: malformed verifynodes line", f"{s.notes}")
                if v is not None:
                    chk(v <= nodes, "mcts: verifynodes above the node count", f"{s.notes} {s.final}")
                    chk(w + q <= nodes <= w + q + v, "mcts: node parts do not add up",
                        f"walk {w} q {q} verify {v} nodes {nodes}")
                if rv is not None:
                    chk(0 <= rv <= ROOT_VERIFY_DEPTH[min(3, eff["pack"])], "mcts: rootverify above the pack depth",
                        f"{s.notes}")
            if s.score is not None and s.score[0] == "mate" and s.score[1] > 0:
                chk(len(s.pv) == 2 * s.score[1] - 1, "mcts: mate pv is not 2n-1 moves",
                    f"{s.final}")
            if s.score is not None and s.score[0] == "mate" and s.score[1] < 0:
                chk(len(s.pv) == -2 * s.score[1], "mcts: pv of a mate against is not 2n moves", f"{s.final}")
    elif family == "planner":
        check_plan_line(rep, st, chk)
        if eff["pack"] >= 1:
            pc = st.get("plancheck")
            chk(pc in ("skipped", "kept", "overruled"), "planner: malformed plancheck line", f"{s.notes}")
            if pc == "skipped":
                rep.seen("planner check skipped")
            elif pc == "kept":
                rep.seen("planner check kept")
            op = st.get("oppplan")
            chk(op == "-" or op in PLANS + ["none"], "planner: unknown oppplan", f"{s.notes}")
            if eff["pack"] < 2:
                chk(op == "-", "planner: oppplan below pack level 2", f"{s.notes}")
            if pc == "overruled":
                rep.seen("planner overruled")
                chk(len(legal) > 1, "planner: overruled a single legal move", f"{s.notes}")


TARGET_RE = re.compile(r"sq:[a-h][1-8]|file:[a-h]|wing:q|-")


def check_plan_line(rep, st, chk):
    plan = st.get("plan")
    chk(plan in PLANS + ["none"], "planner: unknown plan name", f"plan={plan}")
    tgt = st.get("plantarget", "")
    chk(TARGET_RE.fullmatch(tgt) is not None, "planner: malformed plantarget", f"plantarget={tgt}")
    if plan in ("none", "trade_down"):
        chk(tgt == "-", "planner: none/trade_down with a target", f"plan={plan} plantarget={tgt}")
    elif plan in PLANS:
        chk(tgt != "-", "planner: plan without a target", f"plan={plan} plantarget={tgt}")
    chk(as_int(st.get("planage")) is not None and as_int(st.get("planage")) >= 0, "planner: malformed planage",
        f"{st}")
    chk(st.get("planchange") in ("0", "1") and st.get("planfit") in ("0", "1"),
        "planner: planchange/planfit not 0/1", f"{st}")
    if plan:
        rep.seen(f"plan {plan}")


def check_search(rep, s, pos, profile, node_cap, where, expect_book=None, base=None, searchmoves=None, hash_mb=16):
    """Structural checks of one search answer of any family. `node_cap`
    is the hard cap the contract gives this search (None = no node limit)."""
    board = board_of(pos)
    legal = [m.uci() for m in board.legal_moves]
    family = profile.get("family", "baseline")
    ok = True

    def chk(cond, title, detail=""):
        nonlocal ok
        if not rep.check(cond, f"{family}: {title}", lambda: f"{detail} :: {where()}"):
            ok = False

    internal = [n for n in s.notes if "internal error" in n]
    chk(not internal, "internal error reported by the engine", f"{internal}")
    rep.seen(f"{family} searches")
    for key in ("stop", "style", "tilt", "reason", "hcheck", "plancheck", "treefull"):
        if key in s.strings:
            rep.seen(f"{key}={s.strings[key]}")
    if s.book:
        rep.seen("book")
    if s.score is not None and s.score[0] == "mate":
        rep.seen("mate score")
    if not legal:
        chk(s.bestmove == "0000", "no legal move but bestmove is not 0000", f"bestmove {s.bestmove}")
        chk(s.nodes == 0, "no legal move but nodes is not 0", f"nodes {s.nodes}")
        check_lines(rep, s, board, legal, profile, chk)
        return ok
    chk(s.bestmove in legal, "illegal bestmove", f"bestmove {s.bestmove}")
    allowed = list(dict.fromkeys(m for m in (searchmoves or []) if m in legal))
    if allowed:
        chk(s.bestmove in allowed, "bestmove outside go searchmoves", f"bestmove {s.bestmove} list {allowed}")
        if s.pv:
            chk(s.pv[0] in allowed, "pv starts outside go searchmoves", f"pv {s.pv[:2]} list {allowed}")
        rep.seen("searchmoves")
    chk(s.final is not None and s.nodes is not None, "no final info line with a node count", f"{s.lines[-3:]}")
    if s.final is None or s.nodes is None:
        return ok
    chk(len(s.lines) >= 2 and s.lines[-2] == s.final, "final info line is not directly before bestmove",
        f"{s.lines[-3:]}")
    if expect_book is None:
        expect_book = m2.is_book(profile, pos, node_cap)
    chk(s.book == expect_book, "opening-knowledge move expected/unexpected", f"book={s.book} expected={expect_book}")
    if s.book:
        chk(s.nodes == 0, "book move does not report nodes 0", f"nodes {s.nodes}")
        prev = s.lines[s.final_index - 1] if s.final_index else ""
        m = re.fullmatch(r"info string book=1 realnodes=(\d+)", prev)
        chk(m is not None, "book line is not directly before the final info line", f"{s.lines[-4:]}")
        if m and base is not None:
            chk(int(m.group(1)) <= BOOK_FACTOR * base, "book search above 8 x BaseBudget",
                f"realnodes {m.group(1)} base {base}")
            chk(int(m.group(1)) == BOOK_FACTOR * base or s.strings.get("stop") in ("depth", "stop", "time"),
                "book search did not use 8 x BaseBudget and did not say why",
                f"realnodes {m.group(1)} base {base} stop={s.strings.get('stop')}")
    elif node_cap is not None:
        chk(s.nodes <= node_cap, "node count above the hard cap", f"nodes {s.nodes} cap {node_cap}")
    chk(s.strings.get("family") == family, "family info string wrong or missing", f"{s.notes}")
    stop = s.strings.get("stop")
    chk(stop in ("nodes", "depth", "budget", "time", "stop"), "unknown stop reason", f"{s.notes}")
    if stop == "budget":
        chk(len(legal) == 1 and not effective(profile)["referee"], "stop=budget without a single legal move",
            f"{s.notes}")
    if "tilt" in s.strings:
        chk(not s.book and not effective(profile)["referee"], "tilt on a book move or a referee search", f"{s.notes}")
    if s.pv:
        chk(s.pv[0] == s.bestmove, "pv does not start with bestmove", f"pv {s.pv[:3]} bestmove {s.bestmove}")
        b = board.copy()
        for u in s.pv:
            try:
                mv = chess.Move.from_uci(u)
            except ValueError:
                mv = None
            if mv is None or mv not in b.legal_moves:
                chk(False, "pv is not a legal line", f"pv {s.pv} breaks at {u}")
                break
            b.push(mv)
    else:
        chk(node_cap == 0 or s.depth == 0 or s.book, "no pv although something was searched", s.final)
    if s.score is not None:
        kind, value = s.score
        chk(kind in ("cp", "mate"), "unknown score kind", s.final)
        if kind == "cp":
            chk(abs(value) < 29871, "centipawn score inside the mate range", s.final)
        else:
            chk(value != 0, "mate 0 with legal moves", s.final)
    else:
        chk(False, "final info line without a score", s.final)
    check_mate_claim(rep, s, board, chk, allowed)
    eff = effective(profile)
    style = s.strings.get("style")
    changed = s.strings.get("hcheck") == "demoted" or s.strings.get("plancheck") == "overruled"
    if eff["referee"]:
        chk(style is None and "stylenodes" not in s.strings, "referee prints style lines", f"{s.notes}")
    else:
        chk(style in ("best", "pick", "off"), "style info string missing", f"{s.notes}")
        if style in ("best", "pick"):
            chk(s.strings.get("window") == str(eff["window"]), "style window differs from the profile",
                f"window={s.strings.get('window')} expected {eff['window']}")
            try:
                chk(1 <= int(s.strings["depth"]) <= (s.depth or 0),
                    "style depth is not between 1 and the completed depth", f"{s.notes} {s.final}")
                chk(int(s.strings["candidates"]) >= (1 if style == "pick" else 0),
                    "style candidate count is impossible", f"{s.notes}")
            except (KeyError, ValueError):
                chk(False, "style line is incomplete", f"{s.notes}")
        if style == "off":
            reason = s.strings.get("reason")
            chk(reason in ("forced", "depth", "score", "mate"), "style=off without a known reason", f"{s.notes}")
            if reason == "forced":
                chk(len(legal) == 1 or len(allowed) == 1, "style=off reason=forced with several moves", f"{s.notes}")
            if reason == "mate" and not changed:
                chk(s.score is not None and s.score[0] == "mate", "style=off reason=mate without a mate score",
                    f"{s.notes} {s.final}")
            if reason == "score" and not changed:
                chk(s.score is not None and s.score[0] == "cp" and abs(s.score[1]) > 200,
                    "style=off reason=score with a score inside 200 cp", f"{s.notes} {s.final}")
        if len(legal) == 1 or len(allowed) == 1:
            chk(style == "off" and s.strings.get("reason") == "forced",
                "single (searchmoves) move without style=off reason=forced", f"{s.notes}")
        if style == "pick":
            neutral = all(eff[a] == 0 for a in ("aggression", "materialism", "structure", "trade"))
            chk(not neutral, "a neutral personality picked a candidate", f"{s.notes}")
            try:
                bestcp = int(s.strings["bestcp"])
                window = int(s.strings["window"])
                chk(s.strings["best"] in legal and (s.strings["best"] != s.bestmove or changed),
                    "style=pick names a wrong best move", f"{s.notes} bestmove {s.bestmove}")
                if not changed:
                    chk(s.score is not None and s.score[0] == "cp" and bestcp - window <= s.score[1] <= bestcp,
                        "picked candidate's score is outside the style window", f"{s.notes} {s.final}")
                chk(abs(bestcp) <= 200, "style choice although the best score is beyond 200 cp", f"{s.notes}")
            except (KeyError, ValueError):
                chk(False, "style=pick line is incomplete", f"{s.notes}")
        if not s.book:
            for key in ("qnodes", "stylenodes"):
                if key in s.strings:
                    chk(as_int(s.strings[key]) is not None and int(s.strings[key]) <= s.nodes,
                        f"{key} above the node count", f"{s.notes} {s.final}")
    if not s.book:
        for l in s.lines[: s.final_index]:
            if l.startswith("info depth"):
                t = l.split()
                n = int(t[t.index("nodes") + 1])
                if n > s.nodes:
                    chk(False, "intermediate info line shows more nodes than the final one", l)
                    break
    else:
        chk(not [l for l in s.lines if l.startswith("info depth")][:-1], "book move prints intermediate info lines",
            "")
    check_lines(rep, s, board, legal, profile, chk, searchmoves, base, hash_mb)
    return ok


# --------------------------------------------------------------------------
# Section: nodes
# --------------------------------------------------------------------------


def family_fixed_profiles(family):
    out = [
        {"family": family},
        {"family": family, "abilities": {a: 1 for a in ABILITIES}},
        {"family": family, "abilities": {a: 20 for a in ABILITIES}},
    ]
    for lvl in (1, 2, 3):
        out.append({"family": family, "abilities": {"opening": 1}, "talent": {"stage": 0, "pack_level": lvl}})
        out.append({"family": family, "referee": True, "talent": {"pack_level": lvl}})
    out.append({"family": family, "abilities": {"opening": 1, "memory": 1, "vision": 1},
                "talent": {"pack_level": 3}})
    return out


def pick_searchmoves(rng, board):
    legal = [m.uci() for m in board.legal_moves]
    if len(legal) < 2 or rng.random() < 0.6:
        return None
    k = rng.choice([1, 1, 2, 3])
    lst = rng.sample(legal, min(k, len(legal)))
    if rng.random() < 0.2:
        lst.append("a1a1" if rng.random() < 0.5 else "e2e4")  # possibly illegal
    return lst


def section_nodes(rep, args):
    budgets = [0, 1, 2, 3, 7, 20, 64, 150, 333, 1000, 1024, 1025, 2500, 6000]
    for family in args.families:
        rng = random.Random(fseed(args, family, 1))
        positions = random_positions(rng, 36) + [(f, []) for f in SPECIAL_FENS + TERMINAL_FENS]
        profiles = [fam_profile(rng, family) for _ in range(args.profiles)]
        for p in profiles[::2]:
            p["abilities"]["opening"] = 1  # more ordinary moves
        profiles += [fam_profile(rng, family, referee=True) for _ in range(2)]
        profiles += family_fixed_profiles(family)
        e = fresh(args.engine, f"nodes-{family}")
        try:
            for pi, profile in enumerate(profiles):
                base = rng.choice([100, 200, 500, 1000])
                seed = rng.randrange(2**64)
                notes = e.configure(profile=profile, seed=seed, base_budget=base, node_clock=False)
                rep.check(not notes, f"{family}: valid profile produced a note", f"{notes} :: {json.dumps(profile)}")
                for pos in rng.sample(positions, 8):
                    board = board_of(pos)
                    for n in rng.sample(budgets, 4):
                        if rng.random() < 0.5:
                            e.send("ucinewgame")
                        sm = pick_searchmoves(rng, board)
                        go = f"nodes {n}" + (" searchmoves " + " ".join(sm) if sm else "")
                        s = e.search(pos, go)
                        where = lambda: repro(profile, pos, go, seed, base, False)
                        check_search(rep, s, pos, profile, n, where, base=base, searchmoves=sm)
                        if s.nodes is not None and not s.book and board.legal_moves.count():
                            full = s.nodes == n or s.strings.get("stop") == "depth"
                            rep.check(full, f"{family}: go nodes N stopped early without stop=depth",
                                      lambda: f"nodes {s.nodes} of {n}, stop={s.strings.get('stop')} :: {where()}")
            print(f"  nodes: {family} done ({len(profiles)} profiles)", flush=True)
        finally:
            e.close()


# --------------------------------------------------------------------------
# Section: clock
# --------------------------------------------------------------------------


def section_clock(rep, args):
    remainings = [0, 1, 2, 5, 14, 15, 16, 29, 30, 31, 44, 45, 46, 60, 100, 333, 1000, 5000, 30000, 90000]
    incs = [0, 0, 1, 7, 50, 250, 1000]
    for family in args.families:
        rng = random.Random(fseed(args, family, 2))
        positions = random_positions(rng, 36) + [(f, []) for f in SPECIAL_FENS]
        profiles = [fam_profile(rng, family) for _ in range(args.profiles)]
        for p in profiles[::2]:
            p["abilities"]["opening"] = 1  # more ordinary moves
        profiles += [fam_profile(rng, family, referee=True)]
        for habit in (-200, -1, 0, 1, 200):
            profiles.append({"family": family, "abilities": {"opening": 1}, "personality": {"budget_habit": habit}})
        profiles.append({"family": family, "personality": {"budget_habit": 200},
                         "talent": {"stage": 2, "pack_level": 2, "flaw": "budget_binge"}})
        profiles.append({"family": family, "abilities": {"opening": 1}, "talent": {"pack_level": 3}})
        e = fresh(args.engine, f"clock-{family}")
        try:
            for profile in profiles:
                base = rng.choice([100, 200, 500])
                seed = rng.randrange(2**64)
                e.configure(profile=profile, seed=seed, base_budget=base, node_clock=True)
                eff = effective(profile)
                for pos in rng.sample(positions, 8):
                    board = board_of(pos)
                    white = board.turn == chess.WHITE
                    for _ in range(4):
                        rem = rng.choice(remainings)
                        inc = rng.choice(incs)
                        orem, oinc = rng.choice(remainings), rng.choice(incs)
                        w, wi, b, bi = (rem, inc, orem, oinc) if white else (orem, oinc, rem, inc)
                        if rng.random() < 0.1:
                            inc = -rng.choice([1, 50, 10**6])
                            wi, bi = (inc, oinc) if white else (oinc, inc)
                        go = f"wtime {w} btime {b} winc {wi} binc {bi}"
                        if rng.random() < 0.1:
                            go += f" movestogo {rng.choice([1, 2, 40])}"
                        sm = pick_searchmoves(rng, board) if rng.random() < 0.3 else None
                        if sm:
                            go += " searchmoves " + " ".join(sm)
                        if rng.random() < 0.6:
                            e.send("ucinewgame")
                        s = e.search(pos, go)
                        cap = allowance(rem, inc, eff["budget_habit"])
                        where = lambda: repro(profile, pos, go, seed, base, True, f"(allowance {cap})")
                        check_search(rep, s, pos, profile, cap, where, base=base, searchmoves=sm)
                        if s.nodes is None or s.book:
                            continue
                        rep.check(s.nodes <= rem, f"{family}: node count above the remaining budget",
                                  lambda: f"nodes {s.nodes} remaining {rem} :: {where()}")
                        n_legal = board.legal_moves.count()
                        if n_legal == 1 and not eff["referee"]:
                            hard = max(cap // 4, min(cap, 1))
                            rep.check(s.nodes <= hard, f"{family}: single reply used more than a quarter",
                                      lambda: f"nodes {s.nodes} cap {hard} :: {where()}")
                        elif n_legal > 1:
                            full = s.nodes == cap or s.strings.get("stop") == "depth"
                            rep.check(full, f"{family}: clocked move did not use its allowance (no stop=depth)",
                                      lambda: f"nodes {s.nodes} allowance {cap} stop={s.strings.get('stop')} :: "
                                              f"{where()}")
            e.configure(profile={"family": family, "abilities": {"opening": 1}}, node_clock=True)
            s = e.search((None, []), "btime 5000 binc 100")
            rep.check(s.nodes == 0 and s.bestmove in [m.uci() for m in chess.Board().legal_moves],
                      f"{family}: go without the mover's clock under NodeClock", f"{s.lines}")
            print(f"  clock: {family} done", flush=True)
        finally:
            e.close()


# --------------------------------------------------------------------------
# Section: repeat
# --------------------------------------------------------------------------


def section_repeat(rep, args):
    for family in args.families:
        rng = random.Random(fseed(args, family, 3))
        for ci in range(args.profiles):
            profile = fam_profile(rng, family) if ci % 6 != 5 else fam_profile(rng, family, referee=True)
            base = rng.choice([100, 300, 800])
            seed = rng.randrange(2**64)
            clock = rng.random() < 0.7
            line = game_line(rng, 60)
            start = rng.choice([0, 1, 6, 7, 14, 15, 20])
            if clock:
                script = clocked_script(rng, line, start, 7, base, rng.choice([1, 1, 2, 4]))
            else:
                script = [((None, line[: start + 2 * k]), f"nodes {rng.choice([50, 400, 1500, 3000])}")
                          for k in range(7) if start + 2 * k <= len(line)]
            if not script:
                continue
            opts = dict(profile=profile, seed=seed, base_budget=base, node_clock=clock)
            where = lambda: (f"BaseBudget={base} NodeClock={clock} Seed={seed} Profile={json.dumps(profile)} | "
                             + " ; ".join(f"position {pos_text(p)} go {g}" for p, g in script))
            a = fresh(args.engine, "rep-a")
            b = fresh(args.engine, "rep-b")
            c = fresh(args.engine, "rep-c")
            try:
                a.configure(**opts)
                t1 = run_script(a, script)
                for s, (pos, go) in zip(t1, script):
                    rep.check(not [n for n in s.notes if "internal error" in n], f"{family}: internal error",
                              lambda: f"{s.notes} :: {where()}")
                b.configure(**opts)
                t2 = run_script(b, script)
                rep.check(same(t1, t2), f"{family}: two fresh processes differ",
                          lambda: f"{first_diff(t1, t2)} :: {where()}")
                b.send("ucinewgame")
                t3 = run_script(b, script)
                rep.check(same(t1, t3), f"{family}: replay after ucinewgame differs from a fresh process",
                          lambda: f"{first_diff(t1, t3)} :: {where()}")
                other_family = rng.choice(FAMILIES)
                other = fam_profile(rng, other_family)
                c.configure(profile=other, seed=rng.randrange(2**64), base_budget=rng.choice([100, 1000]),
                            node_clock=not clock, hash_mb=rng.choice([1, 4]), draw_score=rng.choice([-50, 0, 80]))
                for pos in random_positions(rng, 3):
                    c.search(pos, rng.choice(["nodes 700", "wtime 9000 btime 9000 winc 10 binc 10", "depth 3"]))
                # The same family with another profile, mid-game, then the real one.
                c.configure(profile=fam_profile(rng, family), newgame=False)
                for pos, go in script[:2]:
                    c.search(pos, go)
                c.configure(hash_mb=16, draw_score=0, **opts)
                t4 = run_script(c, script)
                rep.check(same(t1, t4), f"{family}: process with unrelated earlier work differs from a fresh one",
                          lambda: f"{first_diff(t1, t4)} :: other={json.dumps(other)} :: {where()}")
                c.configure(profile=other, seed=1, base_budget=100, node_clock=False)
                c.setopt("Profile", json.dumps(profile))
                c.setopt("Seed", seed)
                c.setopt("NodeClock", "true" if clock else "false")
                c.setopt("BaseBudget", base)
                c.ready()
                t5 = run_script(c, script)
                rep.check(same(t1, t5), f"{family}: option order changes the result (no ucinewgame after setoption)",
                          lambda: f"{first_diff(t1, t5)} :: {where()}")
                # A profile or option change clears every table and the game
                # state, without ucinewgame (interface section 2).
                kind = ci % 3
                if kind == 0:
                    c.setopt("Profile", json.dumps(other))
                    c.ready()
                    for pos, go in script[:3]:
                        c.search(pos, go)
                    c.setopt("Profile", json.dumps(profile))
                elif kind == 1:
                    c.setopt("Seed", (seed + 1) % 2**64)
                    c.setopt("Seed", seed)
                else:
                    c.setopt("Hash", 4)
                    c.setopt("Hash", 16)
                c.ready()
                t6 = run_script(c, script)
                rep.check(same(t1, t6), f"{family}: a mid-game option/profile change does not clear the state",
                          lambda: f"{first_diff(t1, t6)} :: change kind {kind} :: {where()}")
            finally:
                a.close()
                b.close()
                c.close()
        print(f"  repeat: {family} done", flush=True)


# --------------------------------------------------------------------------
# Section: referee
# --------------------------------------------------------------------------


def section_referee(rep, args):
    for family in args.families:
        rng = random.Random(fseed(args, family, 4))
        positions = random_positions(rng, 20) + [(f, []) for f in SPECIAL_FENS[:12]]
        for pack in (0, 2, 3) if family != "alphabeta" else (0, 1, 2, 3):
            base = rng.choice([200, 600])
            ab = {"family": "alphabeta", "referee": True, "talent": {"pack_level": pack}}
            plain = {"family": family, "referee": True, "talent": {"pack_level": pack}}
            noisy = {"family": family, "referee": True,
                     "abilities": {a: rng.randint(1, 20) for a in ABILITIES},
                     "personality": {a: rng.choice([-200, 200, 77]) for a in AXES},
                     "talent": {"stage": rng.randint(0, 3), "pack_level": pack, "flaw": rng.choice(FLAWS),
                                "style_window_cp": 45},
                     "eval_weights": {"mobility": 2000, "material": 900}}
            tasks = [(pos, f"nodes {rng.choice([1, 40, 300, 1200, 4000])}") for pos in positions]
            ref = fresh(args.engine, "ref-ab")
            try:
                ref.configure(profile=ab, seed=0, base_budget=base, node_clock=False)
                expected = {}
                evals = {}
                for i, (pos, go) in enumerate(tasks):
                    ref.send("ucinewgame")
                    expected[i] = ref.search(pos, go)
                    ref.send("eval")
                    evals[i] = ref.read_until(lambda l: l.startswith("eval"), 20)[-1]
            finally:
                ref.close()
            fam_prefix = ("info string family=",)
            variants = [
                ("same tasks", plain, 0, 0, False, True),
                ("no ucinewgame, shuffled", plain, 0, 0, False, False),
                ("other Seed", plain, rng.randrange(1, 2**64), 0, False, False),
                ("other DrawScore", plain, 0, rng.choice([-300, 250]), False, False),
                ("ignored profile members", noisy, rng.randrange(2**64), -40, False, False),
                ("NodeClock on", plain, 5, 0, True, False),
                ("other BaseBudget", plain, 0, 0, False, False),
            ]
            for label, profile, seed, draw, clock, newgame in variants:
                o = fresh(args.engine, "ref-o")
                try:
                    b2 = base if label != "other BaseBudget" else rng.choice([100, 20000, 10**8])
                    o.configure(profile=profile, seed=seed, base_budget=b2, node_clock=clock, draw_score=draw)
                    order = list(range(len(tasks)))
                    if not newgame:
                        rng.shuffle(order)
                    for i in order:
                        pos, go = tasks[i]
                        if newgame:
                            o.send("ucinewgame")
                        s = o.search(pos, go)
                        n = int(go.split()[1])
                        where = lambda: repro(profile, pos, go, seed, base, clock, f"DrawScore={draw}")
                        if label == "same tasks":
                            check_search(rep, s, pos, profile, n, where, expect_book=False, base=base)
                        rep.check(
                            strip_lines(s, fam_prefix) == strip_lines(expected[i], fam_prefix),
                            f"{family}: referee answer differs from the alpha-beta referee ({label})",
                            lambda: (f"got {s.norm[-2:]} expected {expected[i].norm[-2:]} :: {where()}"),
                        )
                        if label in ("same tasks", "ignored profile members"):
                            o.send("eval")
                            ev = o.read_until(lambda l: l.startswith("eval"), 20)[-1]
                            rep.check(ev == evals[i], f"{family}: referee eval differs from the alpha-beta referee",
                                      lambda: f"{ev} v {evals[i]} :: {where()}")
                finally:
                    o.close()
        print(f"  referee: {family} done", flush=True)


# --------------------------------------------------------------------------
# Section: seed
# --------------------------------------------------------------------------


def section_seed(rep, args):
    for family in args.families:
        rng = random.Random(fseed(args, family, 5))
        line_positions = [(None, game_line(rng, rng.choice([16, 17, 24, 31, 40]))) for _ in range(10)]
        quiet = noisy = noisy_same = 0
        for ci in range(args.profiles):
            kind = ci % 4
            if kind == 0:
                profile = fam_profile(rng, family, talent=False, noise=False)
            elif kind == 1:
                profile = fam_profile(rng, family, talent={"stage": rng.randint(1, 3), "pack_level": rng.randint(0, 3),
                                                           "flaw": rng.choice(["none", "endgame", "budget_binge"])})
            elif kind == 2:
                profile = fam_profile(rng, family, talent=False, noise=True)
                profile["abilities"]["opening"] = 1
            else:
                profile = fam_profile(rng, family, talent=False, noise=False)
                profile["abilities"]["mental"] = rng.randint(1, 10)
            if rng.random() < 0.4:
                profile.setdefault("talent", {})["pack_level"] = rng.randint(1, 3)
            base = rng.choice([200, 500])
            script = [(pos, f"nodes {rng.choice([300, 1500, 4000])}") for pos in rng.sample(line_positions, 5)]
            seeds = [rng.randrange(2**64) for _ in range(3)] + [0, 2**64 - 1]
            outs = []
            for seed in seeds:
                e = fresh(args.engine, "seed")
                try:
                    e.configure(profile=profile, seed=seed, base_budget=base, node_clock=False)
                    out = []
                    for pos, go in script:
                        e.send("ucinewgame")
                        out.append(e.search(pos, go))
                    outs.append(out)
                finally:
                    e.close()
            expect_noise = m2.noise_possible(profile, clocked=False)
            where = lambda: (f"BaseBudget={base} seeds={seeds} Profile={json.dumps(profile)} | "
                             + " ; ".join(f"position {pos_text(p)} go {g}" for p, g in script))
            if not expect_noise:
                quiet += 1
                for out in outs[1:]:
                    rep.check(same(outs[0], out), f"{family}: seed changes the play of a player without noise",
                              lambda: f"{first_diff(outs[0], out)} :: {where()}")
            else:
                noisy += 1
                if all(same(outs[0], out) for out in outs[1:]):
                    noisy_same += 1
                    rep.check(effective(profile)["focus"] >= 18, f"{family}: seed has no effect although noise is on",
                              where)
        print(f"  seed: {family}: {quiet} noise-free, {noisy} noisy ({noisy_same} unaffected)", flush=True)


# --------------------------------------------------------------------------
# Section: talent
# --------------------------------------------------------------------------


def run_fresh(args, profile, seed, base, script, clock=True, tag="t"):
    e = fresh(args.engine, tag)
    try:
        notes = e.configure(profile=profile, seed=seed, base_budget=base, node_clock=clock)
        return notes, run_script(e, script)
    finally:
        e.close()


def section_talent(rep, args):
    for family in args.families:
        rng = random.Random(fseed(args, family, 6))
        n = max(3, args.profiles // 2)
        for ci in range(n):
            plain = fam_profile(rng, family, talent=False)
            base = rng.choice([200, 500])
            seed = rng.randrange(2**64)
            script = clocked_script(rng, game_line(rng, 50), rng.choice([0, 1, 12, 13]), 7, base)
            _, t0 = run_fresh(args, plain, seed, base, script, tag="talent-ref")
            blocks = [{"stage": 0}, {}, {"stage": 0, "pack_level": 0},
                      {"stage": 0, "pack_level": 0, "flaw": rng.choice(FLAWS)},
                      {"stage": 0, "pack_level": 0, "flaw": rng.choice(FLAWS[1:]), "style_window_cp": 20}]
            for block in rng.sample(blocks, 2):
                p = dict(plain)
                p["talent"] = block
                notes, t1 = run_fresh(args, p, seed, base, script, tag="talent")
                rep.check(not notes, f"{family}: stage-0 talent block produced a note", f"{notes} {block}")
                rep.check(same(t0, t1), f"{family}: stage-0 talent block changes the play",
                          lambda: (f"{first_diff(t0, t1)} :: BaseBudget={base} NodeClock=true Seed={seed} "
                                   f"Profile={json.dumps(p)} v without talent | "
                                   + " ; ".join(f"position {pos_text(q)} go {g}" for q, g in script)))
        for ci in range(n):
            stage = rng.randint(1, 3)
            pack = rng.randint(0, 3)
            flaw = rng.choice(["none", "endgame", "budget_binge"])
            talent = {"stage": stage, "pack_level": pack, "flaw": flaw}
            if rng.random() < 0.5:
                talent["style_window_cp"] = rng.randint(20, 50)
            awake = fam_profile(rng, family, talent=talent)
            twin = json.loads(json.dumps(awake))
            twin["abilities"] = {a: 20 for a in ABILITIES}
            twin["talent"] = {"stage": 0, "pack_level": pack,
                              "style_window_cp": talent.get("style_window_cp", STYLE_WINDOW_BY_STAGE[stage])}
            if flaw == "endgame":
                twin["abilities"]["endgame"] = 3
            elif flaw == "budget_binge":
                twin.setdefault("personality", {})["budget_habit"] = -200
            base = rng.choice([200, 500])
            seed = rng.randrange(2**64)
            script = clocked_script(rng, game_line(rng, 50), rng.choice([0, 1, 12, 13]), 7, base)
            _, ta = run_fresh(args, awake, seed, base, script, tag="awake")
            _, tb = run_fresh(args, twin, seed, base, script, tag="twin")
            rep.check(same(ta, tb), f"{family}: awakened talent does not play like its all-20 twin",
                      lambda: (f"{first_diff(ta, tb)} :: BaseBudget={base} NodeClock=true Seed={seed} "
                               f"Profile={json.dumps(awake)} v Profile={json.dumps(twin)} | "
                               + " ; ".join(f"position {pos_text(q)} go {g}" for q, g in script)))
        # glass_mental: mental 6 and tilt at -60; the twin is mental 6 only
        # when the score condition does not differ, so only the mental=6
        # budget-tilt part is comparable: skip, but the flaw must not be
        # inert when stage >= 1 (seen through the tilt lines in selfplay).
        for ci in range(n):
            plain = fam_profile(rng, family)
            other = json.loads(json.dumps(plain))
            other["abilities"]["calc"] = rng.randint(1, 20)
            other["abilities"]["diligence"] = rng.randint(1, 20)
            other["name"] = "someone else"
            other["unknown"] = {"x": [1, 2, {"y": None}]}
            other["abilities"]["speed"] = 3
            base = rng.choice([200, 500])
            seed = rng.randrange(2**64)
            script = clocked_script(rng, game_line(rng, 50), rng.choice([0, 1, 12, 13]), 7, base)
            n1, ta = run_fresh(args, plain, seed, base, script, tag="inert")
            n2, tb = run_fresh(args, other, seed, base, script, tag="inert")
            rep.check(not n1 and not n2, f"{family}: unknown keys produce notes", f"{n1} {n2}")
            rep.check(same(ta, tb), f"{family}: calc, diligence, name or unknown keys change the play",
                      lambda: (f"{first_diff(ta, tb)} :: BaseBudget={base} Seed={seed} "
                               f"Profile={json.dumps(plain)} v Profile={json.dumps(other)}"))
        for ci in range(max(2, n // 2)):
            sparse = fam_profile(rng, family, talent=rng.choice([False, None]))
            full = json.loads(json.dumps(sparse))
            full["abilities"] = {a: sparse.get("abilities", {}).get(a, 10) for a in ABILITIES}
            full["personality"] = {a: sparse.get("personality", {}).get(a, 0) for a in AXES}
            t = dict(sparse.get("talent") or {})
            full["talent"] = {"stage": t.get("stage", 0), "pack_level": t.get("pack_level", 0),
                              "flaw": t.get("flaw", "none"),
                              "style_window_cp": t.get("style_window_cp", STYLE_WINDOW_BY_STAGE[t.get("stage", 0)])}
            full["referee"] = False
            full["eval_weights"] = {g: sparse.get("eval_weights", {}).get(g, 1000) for g in GROUPS}
            base = rng.choice([200, 500])
            seed = rng.randrange(2**64)
            script = clocked_script(rng, game_line(rng, 50), rng.choice([0, 1, 12, 13]), 7, base)
            _, ta = run_fresh(args, sparse, seed, base, script, tag="defaults")
            _, tb = run_fresh(args, full, seed, base, script, tag="defaults")
            rep.check(same(ta, tb), f"{family}: a missing member does not behave like its documented default",
                      lambda: (f"{first_diff(ta, tb)} :: BaseBudget={base} Seed={seed} "
                               f"Profile={json.dumps(sparse)} v Profile={json.dumps(full)}"))
        # Read-only commands between the moves of a game change nothing.
        for ci in range(2):
            profile = fam_profile(rng, family)
            base = rng.choice([200, 500])
            seed = rng.randrange(2**64)
            script = clocked_script(rng, game_line(rng, 50), rng.choice([0, 1, 12, 13]), 7, base)
            a = fresh(args.engine, "quiet")
            b = fresh(args.engine, "chatty")
            try:
                a.configure(profile=profile, seed=seed, base_budget=base, node_clock=True)
                b.configure(profile=profile, seed=seed, base_budget=base, node_clock=True)
                t1 = run_script(a, script)
                t2 = []
                for pos, go in script:
                    b.position(pos)
                    for cmd, end in (("legal", "legal"), ("status", "status"), ("fen", "fen"), ("san", "san"),
                                     ("eval", "eval"), ("eval trace", "eval"), ("d", "key"), ("perft 2", "Nodes")):
                        b.send(cmd)
                        b.read_until(lambda l: l.startswith(end), 20)
                    b.ready()
                    b.position(pos)
                    t2.append(b.go(go))
                rep.check(same(t1, t2), f"{family}: read-only commands between moves change the play",
                          lambda: f"{first_diff(t1, t2)} :: BaseBudget={base} Seed={seed} Profile={json.dumps(profile)}")
            finally:
                a.close()
                b.close()
        # Out-of-range values: an info string, and the play of the clamped value.
        pairs = [
            ({"abilities": {"vision": 25, "focus": 0, "memory": 99999999999, "opening": -3}},
             {"abilities": {"vision": 20, "focus": 1, "memory": 20, "opening": 1}}, 4),
            ({"personality": {"aggression": 201, "trade": -1000, "budget_habit": 100000}},
             {"personality": {"aggression": 200, "trade": -200, "budget_habit": 200}}, 3),
            ({"talent": {"stage": 9, "pack_level": 7, "style_window_cp": 500}},
             {"talent": {"stage": 3, "pack_level": 3, "style_window_cp": 50}}, 3),
        ]
        script = clocked_script(rng, game_line(rng, 40), 14, 5, 300)
        for raw, clamped, n_notes in pairs:
            outs = []
            for members in (raw, clamped):
                p = {"family": family, "abilities": {"opening": 1}}
                for k, v in members.items():
                    p[k] = dict(p.get(k, {}), **v)
                outs.append(run_fresh(args, p, 99, 300, script, tag="clamp"))
            rep.check(len([x for x in outs[0][0] if "clamped" in x]) == n_notes and not outs[1][0],
                      f"{family}: clamped profile values are not announced", f"{json.dumps(raw)}: notes {outs[0][0]}")
            rep.check(same(outs[0][1], outs[1][1]), f"{family}: out-of-range value does not play like the clamped one",
                      f"{json.dumps(raw)} v {json.dumps(clamped)}")
        print(f"  talent: {family} done", flush=True)


# --------------------------------------------------------------------------
# Section: book
# --------------------------------------------------------------------------


def section_book(rep, args):
    for family in args.families:
        rng = random.Random(fseed(args, family, 7))
        openings = [chess.Board().fen()] + [board_of(p).fen() for p in random_positions(rng, 4, max_plies=20)]
        compared = 0
        for ci in range(args.profiles):
            opening = rng.choice([1, 2, 3, 5, 8, 10, 13, 17, 19, 20])
            profile = fam_profile(rng, family, talent=rng.choice([False, False, None]))
            if "talent" not in profile or profile["talent"].get("stage", 0) == 0:
                profile.setdefault("abilities", {})["opening"] = opening
            eff = effective(profile)
            nbook = book_moves(eff["opening"])
            base = rng.choice([100, 250, 600])
            seed = rng.randrange(2**64)
            clock = rng.random() < 0.6
            fen = rng.choice(openings)
            board = chess.Board(fen)
            moves = []
            for _ in range(22):
                legal = list(board.legal_moves)
                if not legal or board.is_game_over():
                    break
                m = rng.choice(legal)
                board.push(m)
                moves.append(m.uci())
            start = rng.choice([0, 1])
            script = []
            for ply in range(start, len(moves) + 1, 2):
                pos = (fen, moves[:ply])
                if board_of(pos).is_game_over():
                    break
                if clock:
                    go = f"wtime {20 * base} btime {20 * base} winc {base // 2} binc {base // 2}"
                    cap = allowance(20 * base, base // 2, eff["budget_habit"])
                else:
                    n = rng.choice([1, 50, 700])
                    go = f"nodes {n}"
                    cap = n
                if rng.random() < 0.15:
                    sm = pick_searchmoves(rng, board_of(pos))
                    if sm:
                        go += " searchmoves " + " ".join(sm)
                script.append((pos, go, cap))
            outs = {}
            for fam in (family, "alphabeta"):
                p = with_family(profile, fam)
                e = fresh(args.engine, f"book-{fam}")
                try:
                    e.configure(profile=p, seed=seed, base_budget=base, node_clock=clock)
                    res = []
                    for pos, go, cap in script:
                        s = e.search(pos, go)
                        res.append(s)
                        if fam == family:
                            own_index = len(pos[1]) // 2
                            sm = go.split(" searchmoves ")[1].split() if " searchmoves " in go else None
                            where = lambda: repro(p, pos, go, seed, base, clock, f"(own move {own_index}, book {nbook})")
                            check_search(rep, s, pos, p, cap, where, expect_book=own_index < nbook, base=base,
                                         searchmoves=sm)
                            if s.book:
                                rep.check("tilt" not in s.strings, f"{family}: book move reports a tilt", where)
                    outs[fam] = res
                finally:
                    e.close()
                if family == "alphabeta":
                    break
            if family != "alphabeta":
                prefixes = ("info string family=", "info string plan=")
                for i, (pos, go, cap) in enumerate(script):
                    a, b = outs[family][i], outs["alphabeta"][i]
                    if a.book or b.book:
                        compared += 1
                        rep.check(strip_lines(a, prefixes) == strip_lines(b, prefixes),
                                  f"{family}: book move differs from the alpha-beta book move of the same profile",
                                  lambda: f"{a.norm[-3:]} v {b.norm[-3:]} :: {repro(profile, pos, go, seed, base, clock)}")
            # Seed, abilities other than opening and earlier searches do not matter.
            book_items = [(i, item) for i, item in enumerate(script) if outs[family][i].book]
            if not book_items:
                continue
            other = json.loads(json.dumps(profile))
            if not eff["awakened"]:
                for a in ABILITIES:
                    if a != "opening":
                        other.setdefault("abilities", {})[a] = rng.randint(1, 20)
            o = fresh(args.engine, "book-o")
            try:
                o.configure(profile=other, seed=rng.randrange(2**64), base_budget=base, node_clock=clock)
                order = list(book_items)
                rng.shuffle(order)
                prefixes = ("info string plan=",)  # the plan depends on the game so far
                for i, (pos, go, cap) in order:
                    if rng.random() < 0.5:
                        junk = rng.choice(script)
                        o.search(junk[0], junk[1])
                    s = o.search(pos, go)
                    a = outs[family][i]
                    rep.check(strip_lines(a, prefixes) == strip_lines(s, prefixes),
                              f"{family}: book move depends on seed, abilities or earlier searches",
                              lambda: (f"{a.norm[-3:]} v {s.norm[-3:]} :: {repro(profile, pos, go, seed, base, clock)} "
                                       f"v Profile={json.dumps(other)}"))
            finally:
                o.close()
        e = fresh(args.engine, "book-zero")
        try:
            p = {"family": family, "abilities": {"opening": 20}}
            line = game_line(rng, 30)
            e.configure(profile=p, seed=1, base_budget=200, node_clock=True)
            s = e.search((None, []), "wtime 0 btime 0 winc 0 binc 0")
            rep.check(not s.book and s.nodes == 0, f"{family}: book search on an empty budget", f"{s.lines}")
            s = e.search((None, []), "nodes 0")
            rep.check(not s.book and s.nodes == 0, f"{family}: book search on go nodes 0", f"{s.lines}")
            if len(line) >= 16 and not board_of((None, line[:16])).is_game_over():
                s = e.search((None, line[:16]), "wtime 6000 btime 6000 winc 100 binc 100")
                rep.check(not s.book and (s.nodes == 300 or s.strings.get("stop") == "depth"),
                          f"{family}: move 9 of an opening-20 player is not a normal move", f"{s.lines[-3:]}")
                s = e.search((None, line[:15]), "wtime 6000 btime 6000 winc 100 binc 100")
                rep.check(s.book, f"{family}: move 8 of an opening-20 player is not a book move", f"{s.lines[-3:]}")
        finally:
            e.close()
        print(f"  book: {family} done ({compared} book moves compared with alphabeta)", flush=True)


# --------------------------------------------------------------------------
# Section: hash
# --------------------------------------------------------------------------


def section_hash(rep, args):
    """At small BaseBudget every table is smaller than 1 MiB, so Hash 1, 16
    and 64 must play the same (the knowledge eval cache: Hash only)."""
    for family in args.families:
        rng = random.Random(fseed(args, family, 14))
        for ci in range(max(3, args.profiles // 2)):
            profile = fam_profile(rng, family)
            if rng.random() < 0.5:
                profile.setdefault("talent", {})["pack_level"] = rng.randint(1, 3)
            base = rng.choice([100, 200, 500, 1000])
            seed = rng.randrange(2**64)
            clock = rng.random() < 0.6
            line = game_line(rng, 60)
            start = rng.choice([0, 1, 10, 11, 20])
            if clock:
                script = clocked_script(rng, line, start, 7, base, rng.choice([1, 2, 4]))
            else:
                script = [((None, line[: start + 2 * k]), f"nodes {rng.choice([400, 3000, 6000, 20000])}")
                          for k in range(7) if start + 2 * k <= len(line)]
            outs = []
            for h in (1, 16, 64):
                e = fresh(args.engine, f"hash{h}")
                try:
                    e.configure(profile=profile, seed=seed, base_budget=base, node_clock=clock, hash_mb=h)
                    outs.append((h, run_script(e, script)))
                finally:
                    e.close()
            for h, out in outs[1:]:
                rep.check(same(outs[0][1], out), f"{family}: Hash {outs[0][0]} and {h} play differently at small B",
                          lambda: (f"{first_diff(outs[0][1], out)} :: BaseBudget={base} NodeClock={clock} Seed={seed} "
                                   f"Profile={json.dumps(profile)} | "
                                   + " ; ".join(f"position {pos_text(p)} go {g}" for p, g in script)))
        print(f"  hash: {family} done", flush=True)


# --------------------------------------------------------------------------
# Section: malformed
# --------------------------------------------------------------------------


def section_malformed(rep, args):
    pos = (None, "e2e4 e7e5 g1f3 b8c6 f1c4 f8c5 c2c3 g8f6 d2d3 d7d6 e1g1 e8g8 b1d2 a7a6 c4b3 c5a7".split())
    legal = [m.uci() for m in board_of(pos).legal_moves]
    with tempfile.TemporaryDirectory() as tmpdir:
        for family in args.families:
            fam_values = []
            for label, value in m2.malformed_values(tmpdir):
                if label.startswith("path") or label in ("/dev/null", "/dev/zero", "/proc/self/mem",
                                                         "/proc/self/environ", "fifo", "line above 1 MiB",
                                                         "900 kB string", "deep array 400000", "deep object 150000",
                                                         "unclosed deep array", "60000 keys"):
                    continue
                fam_values.append((label, value.replace('"alphabeta"', f'"{family}"')))
            fam_values += [
                ("family upper case", '{"family":"%s"}' % family.upper()),
                ("family with space", '{"family":" %s"}' % family),
                ("wrong types " + family, '{"family":"%s","abilities":{"vision":"x","memory":1.5},'
                                          '"talent":{"pack_level":"3","stage":[]}}' % family),
                ("valid " + family, '{"family":"%s","abilities":{"opening":1},"talent":{"pack_level":3}}' % family),
            ]
            e = fresh(args.engine, f"malformed-{family}")
            try:
                e.configure(profile={"family": family, "abilities": {"opening": 1}}, seed=5, base_budget=300,
                            node_clock=False)
                for label, value in fam_values:
                    try:
                        e.send(f"setoption name Profile value {value}")
                        notes = e.ready(timeout=30)
                        s = e.search(pos, "nodes 400", timeout=60)
                        internal = [n for n in notes + s.lines if "internal error" in n]
                        rep.check(not internal, f"{family}: internal error after a malformed profile",
                                  f"{label}: {internal}")
                        rep.check(s.bestmove in legal, f"{family}: no legal move after a malformed profile",
                                  f"{label}: bestmove {s.bestmove}")
                        rep.check(s.nodes is not None and s.nodes <= 400,
                                  f"{family}: node cap broken after a malformed profile", f"{label}: nodes {s.nodes}")
                        for cmd in ("eval", "eval trace"):
                            e.send(cmd)
                            e.read_until(lambda l: l.startswith("eval") or "internal error" in l, 20)
                    except EngineProblem as ex:
                        rep.fail(f"{family}: engine died or hung on a malformed profile", f"{label}: {ex}")
                        e.close()
                        e = fresh(args.engine, f"malformed-{family}")
                        e.configure(profile={"family": family, "abilities": {"opening": 1}}, seed=5,
                                    base_budget=300, node_clock=False)
                    rep.count()
                # Family switches in one process, mid-game, with odd searches.
                rng = random.Random(fseed(args, family, 8))
                for _ in range(12):
                    other = fam_profile(rng, rng.choice(FAMILIES + ["baseline"]))
                    e.setopt("Profile", json.dumps(other))
                    e.ready()
                    for go in rng.sample(["nodes 0", "nodes 1", "nodes 900", "depth 2", "wtime 3 btime 3",
                                          "nodes 300 searchmoves e2e4 a7a6", "movetime 20", "depth 1 nodes 50"], 3):
                        s = e.search(pos, go, timeout=60)
                        internal = [n for n in s.lines if "internal error" in n]
                        rep.check(not internal and s.bestmove in legal, f"{family}: family switch broke a search",
                                  f"{json.dumps(other)} go {go}: {internal} bestmove {s.bestmove}")
                    if rng.random() < 0.5:
                        e.send("ucinewgame")
                e.configure(profile={"family": family, "abilities": {"opening": 20, "memory": 20}},
                            seed=2**64 - 1, base_budget=100, node_clock=True, draw_score=10000, hash_mb=1)
                for go in ["wtime 1 btime 1", "wtime -5 btime -5 winc -3 binc -3",
                           "wtime 999999999999999999999 btime 1 winc 999999999999999999999 binc 0 nodes 500",
                           "nodes 200 depth 1", "depth 2", "mate 1", "nodes 99999999999999999999 depth 2",
                           "wtime 3000 btime 3000 movestogo 1", "movetime 50", "nodes -4", "depth 0", "depth -3",
                           "wtime 100 btime 100 winc 100000000000 binc 100000000000", "searchmoves",
                           "nodes 500 searchmoves zz99 e9e9", "nodes 500 searchmoves d1h5 d1h5 d1h5"]:
                    try:
                        s = e.search(pos, go, timeout=120)
                        internal = [n for n in s.lines if "internal error" in n]
                        rep.check(not internal and s.bestmove in legal, f"{family}: odd go command broke the engine",
                                  f"go {go}: {internal} bestmove {s.bestmove}")
                    except EngineProblem as ex:
                        rep.fail(f"{family}: engine died or hung on an odd go command", f"go {go}: {ex}")
                        e.close()
                        e = fresh(args.engine, f"malformed-{family}")
                        e.configure(profile={"family": family}, base_budget=100, node_clock=True)
                rep.check(e.alive(), f"{family}: engine died during the malformed checks", e.stderr_text())
                err = e.stderr_text()
                rep.check(not err.strip(), f"{family}: engine wrote to stderr", err)
            finally:
                e.close()
            print(f"  malformed: {family} done", flush=True)


# --------------------------------------------------------------------------
# Section: weird positions (rare material)
# --------------------------------------------------------------------------


def eval_lines(e, cmd):
    e.send(cmd)
    return e.read_until(lambda l: l.startswith("eval") or "internal error" in l, 20)


def section_weird(rep, args):
    fens = []
    for f in WEIRD_FENS + SPECIAL_FENS:
        try:
            b = chess.Board(f)
        except ValueError:
            continue
        if b.is_valid() and not b.is_game_over():
            fens.append(f)
    for family in args.families:
        rng = random.Random(fseed(args, family, 9))
        profiles = [
            {"family": family, "abilities": {"opening": 1}},
            {"family": family, "abilities": {a: 1 for a in ABILITIES}},
            {"family": family, "abilities": {"opening": 1, "focus": 1, "mental": 1},
             "eval_weights": {g: 4000 for g in GROUPS},
             "personality": {"aggression": 200, "materialism": 200, "structure": 200, "contempt": 200}},
            {"family": family, "talent": {"stage": 3, "pack_level": 3, "style_window_cp": 50},
             "personality": {"aggression": 200, "trade": 200}},
            {"family": family, "talent": {"stage": 2, "pack_level": 2, "flaw": "endgame"}},
            {"family": family, "referee": True, "talent": {"pack_level": 3}},
        ]
        e = fresh(args.engine, f"weird-{family}")
        ab = fresh(args.engine, "weird-ab") if family in ("human", "mcts", "planner") else None
        try:
            for profile in profiles:
                for draw in (0, 10000, -10000):
                    seed = rng.randrange(2**64)
                    e.configure(profile=profile, seed=seed, base_budget=200, node_clock=False, draw_score=draw)
                    if ab is not None:
                        ab.configure(profile=with_family(profile, "alphabeta"), seed=seed, base_budget=200,
                                     node_clock=False, draw_score=draw)
                    for f in fens:
                        pos = (f, [])
                        for go in ("nodes 3000", "nodes 150"):
                            try:
                                s = e.search(pos, go, timeout=120)
                            except EngineProblem as ex:
                                rep.fail(f"{family}: engine died or hung on an unusual position",
                                         f"{ex} :: {repro(profile, pos, go, None, 200, False, f'DrawScore={draw}')}")
                                e.close()
                                e = fresh(args.engine, f"weird-{family}")
                                e.configure(profile=profile, base_budget=200, node_clock=False, draw_score=draw)
                                continue
                            where = lambda: repro(profile, pos, go, seed, 200, False, f"DrawScore={draw}")
                            check_search(rep, s, pos, profile, int(go.split()[1]), where, base=200)
                        out = eval_lines(e, "eval")
                        rep.check(out[-1].startswith("eval"), f"{family}: eval failed on an unusual position",
                                  f"{out[-1]} :: {f} Profile={json.dumps(profile)}")
                        tr = eval_lines(e, "eval trace")
                        rep.check(tr[-1].startswith("eval") and tr[-1] == out[-1],
                                  f"{family}: eval trace failed or differs from eval",
                                  f"{tr[-1]} v {out[-1]} :: {f} Profile={json.dumps(profile)}")
                        if ab is not None and draw == 0:
                            ab.position(pos)
                            want = eval_lines(ab, "eval")
                            rep.check(out[-1] == want[-1], f"{family}: eval differs from the alpha-beta eval",
                                      f"{out[-1]} v {want[-1]} :: {f} Profile={json.dumps(profile)}")
                            want_tr = eval_lines(ab, "eval trace")
                            rep.check(tr == want_tr, f"{family}: eval trace differs from the alpha-beta trace",
                                      f"{[x for x, y in zip(tr, want_tr) if x != y][:1]} :: {f} "
                                      f"Profile={json.dumps(profile)}")
            rep.check(not e.stderr_text().strip(), f"{family}: engine wrote to stderr", e.stderr_text())
        finally:
            e.close()
            if ab is not None:
                ab.close()
        print(f"  weird: {family} done", flush=True)


# --------------------------------------------------------------------------
# Section: fenfuzz
# --------------------------------------------------------------------------


def section_fenfuzz(rep, args):
    for family in args.families:
        rng = random.Random(fseed(args, family, 13))
        profiles = [
            {"family": family, "abilities": {a: 1 for a in ABILITIES}},
            {"family": family, "abilities": {"opening": 1, "endgame": 20, "positional": 20, "focus": 6},
             "personality": {"aggression": 200, "materialism": -200, "structure": 200, "trade": 200},
             "eval_weights": {g: rng.choice([0, 1000, 4000]) for g in GROUPS}},
            {"family": family, "talent": {"stage": 3, "pack_level": 3, "style_window_cp": 50},
             "personality": {"aggression": -200, "trade": -200, "materialism": 200}},
        ]
        engines = []
        accepted = 0
        try:
            for i, profile in enumerate(profiles):
                e = fresh(args.engine, f"fuzz{i}")
                e.configure(profile=profile, seed=rng.randrange(2**64), base_budget=100, node_clock=False)
                engines.append(e)
            for n in range(args.fens):
                fen = random_fen(rng)
                for i, e in enumerate(engines):
                    profile = profiles[i]
                    where = lambda: f"position fen {fen} | Profile={json.dumps(profile)} BaseBudget=100"
                    try:
                        e.send("ucinewgame")
                        e.send("position startpos")
                        e.send(f"position fen {fen}")
                        notes = e.ready(20)
                        if any("invalid fen" in x for x in notes):
                            break
                        if i == 0:
                            accepted += 1
                        e.send("legal")
                        legal = e.read_until(lambda l: l.startswith("legal") or "internal error" in l, 20)[-1].split()[1:]
                        for cmd in ("eval", "eval trace"):
                            out = eval_lines(e, cmd)
                            rep.check(out[-1].startswith("eval"), f"{family}: {cmd} fails on an accepted position",
                                      lambda: f"{out[-1]} :: {where()}")
                        for go in ("nodes 250", "nodes 1500" if n % 5 == 0 else "nodes 30", "nodes 1"):
                            s = e.go(go, timeout=60)
                            internal = [x for x in s.notes if "internal error" in x]
                            rep.check(not internal, f"{family}: internal error on an accepted position",
                                      lambda: f"{internal} :: {where()} | go {go}")
                            if legal:
                                rep.check(s.bestmove in legal, f"{family}: bestmove not among the engine's legal moves",
                                          lambda: f"bestmove {s.bestmove} :: {where()} | go {go}")
                            else:
                                rep.check(s.bestmove == "0000", f"{family}: bestmove without a legal move",
                                          lambda: f"bestmove {s.bestmove} :: {where()} | go {go}")
                            cap = int(go.split()[1])
                            rep.check(s.nodes is not None and (s.nodes <= cap or s.book), f"{family}: node cap broken",
                                      lambda: f"nodes {s.nodes} :: {where()} | go {go}")
                            if s.pv and legal:
                                rep.check(s.pv[0] == s.bestmove, f"{family}: pv does not start with bestmove",
                                          lambda: f"pv {s.pv[:2]} :: {where()} | go {go}")
                    except EngineProblem as ex:
                        rep.fail(f"{family}: engine died or hung on a random position", f"{ex} :: {where()}")
                        e.close()
                        engines[i] = fresh(args.engine, f"fuzz{i}")
                        engines[i].configure(profile=profile, seed=1, base_budget=100, node_clock=False)
            for e in engines:
                rep.check(not e.stderr_text().strip(), f"{family}: engine wrote to stderr", e.stderr_text())
        finally:
            for e in engines:
                e.close()
        print(f"  fenfuzz: {family}: {args.fens} placements, {accepted} accepted", flush=True)


# --------------------------------------------------------------------------
# Section: colours
# --------------------------------------------------------------------------


def section_colours(rep, args):
    """docs/m3-families.md 7.16: the MCTS leaf cache keeps each colour's
    slots apart, so one process searching both colours without ucinewgame
    gives each colour the output of a process that searched only that
    colour. Only MCTS without the pack has no other table that lives
    between moves (the other families keep a transposition table, MCTS
    with the pack its verification table), and the mental rule is off
    (mental 20, go nodes)."""
    if "mcts" not in args.families:
        print("  colours: skipped (mcts not among --families)")
        return
    for family in ["mcts"]:
        rng = random.Random(fseed(args, family, 15))
        for ci in range(max(4, args.profiles)):
            profile = fam_profile(rng, family, talent=False)
            profile["abilities"]["mental"] = 20
            profile["abilities"]["opening"] = 1
            base = rng.choice([200, 500])
            seed = rng.randrange(2**64)
            line = game_line(rng, 40)
            plies = list(range(0, min(len(line), 24)))
            n = rng.choice([500, 2000])
            both = fresh(args.engine, "both")
            sides = [fresh(args.engine, "white"), fresh(args.engine, "black")]
            try:
                both.configure(profile=profile, seed=seed, base_budget=base, node_clock=False)
                for e in sides:
                    e.configure(profile=profile, seed=seed, base_budget=base, node_clock=False)
                for ply in plies:
                    pos = (None, line[:ply])
                    if board_of(pos).is_game_over():
                        break
                    a = both.search(pos, f"nodes {n}")
                    b = sides[ply % 2].search(pos, f"nodes {n}")
                    rep.check(a.norm == b.norm,
                              f"{family}: one process for both colours differs from one process per colour",
                              lambda: (f"ply {ply}: {[x for x, y in zip(a.norm, b.norm) if x != y][:1]} v "
                                       f"{[y for x, y in zip(a.norm, b.norm) if x != y][:1]} :: BaseBudget={base} "
                                       f"Seed={seed} Profile={json.dumps(profile)} go nodes {n} line {' '.join(line[:ply])}"))
                    if a.norm != b.norm:
                        break
            finally:
                both.close()
                for e in sides:
                    e.close()
        print(f"  colours: {family} done", flush=True)


# --------------------------------------------------------------------------
# Section: deep
# --------------------------------------------------------------------------


def section_deep(rep, args):
    for family in args.families:
        rng = random.Random(fseed(args, family, 10))
        # Game positions with at least 18 plies of history (no book move even
        # for opening 20), and endgames for the players without a book.
        lines = []
        while len(lines) < 10:
            line = game_line(rng, rng.choice([18, 24, 40, 60, 80]))
            if len(line) >= 18 and not board_of((None, line)).is_game_over():
                lines.append((None, line))
        endings = [(f, []) for f in SPECIAL_FENS[14:21]] + [
            ("8/8/8/4k3/8/8/4P3/4K3 w - - 0 1", []), ("8/8/1k6/8/8/8/6K1/7Q w - - 0 1", []),
            ("8/5k2/8/8/8/8/2K5/R7 b - - 0 1", [])]
        profiles = [
            {"family": family, "referee": True, "talent": {"pack_level": 2}},
            {"family": family, "abilities": {"opening": 1},
             "personality": {"aggression": rng.choice([-200, 200]), "trade": rng.choice([-200, 200])},
             "talent": {"stage": 3, "pack_level": 3, "flaw": rng.choice(FLAWS)}},
            {"family": family, "abilities": {"opening": 1, "memory": 1, "vision": rng.randint(1, 19),
                                             "focus": rng.randint(1, 19)},
             "talent": {"stage": 0, "pack_level": rng.choice([0, 1, 2])}},
            {"family": family, "abilities": {"opening": 1, "memory": 20}, "talent": {"pack_level": 1}},
        ]
        for _ in range(2):
            p = fam_profile(rng, family)
            p["abilities"]["opening"] = 1
            profiles.append(p)
        base = league_base_budget()
        for profile in profiles:
            seed = rng.randrange(2**64)
            eff = effective(profile)
            pool = lines + (endings if eff["opening"] <= 2 or eff["referee"] else [])
            tasks = []
            for pos in rng.sample(pool, 3):
                n = rng.choice([20000, 60000, 150000, 250000])
                tasks.append((pos, f"nodes {n}", n, False))
            for pos in rng.sample(pool, 2):
                rem, inc = rng.choice([(600000, 10000), (150000, 0), (2400000, 40000)])
                tasks.append((pos, f"wtime {rem} btime {rem} winc {inc} binc {inc}",
                              allowance(rem, inc, eff["budget_habit"]), True))
            outs = []
            for run in range(2):
                e = fresh(args.engine, "deep")
                try:
                    out = []
                    for pos, go, cap, clock in tasks:
                        e.configure(profile=profile, seed=seed, base_budget=base, node_clock=clock)
                        s = e.search(pos, go, timeout=300)
                        out.append(s)
                        if run == 0:
                            where = lambda: repro(profile, pos, go, seed, base, clock)
                            check_search(rep, s, pos, profile, cap, where, base=base)
                            if s.nodes is not None and not s.book and board_of(pos).legal_moves.count() > 1:
                                rep.check(s.nodes == cap or s.strings.get("stop") == "depth",
                                          f"{family}: budget not used in full and no stop=depth",
                                          lambda: f"nodes {s.nodes} of {cap} stop={s.strings.get('stop')} :: {where()}")
                    outs.append(out)
                finally:
                    e.close()
            rep.check(same(outs[0], outs[1]), f"{family}: two fresh processes differ at league-size budgets",
                      lambda: f"{first_diff(outs[0], outs[1])} :: BaseBudget={base} Seed={seed} "
                              f"Profile={json.dumps(profile)}")
        print(f"  deep: {family} done", flush=True)


# --------------------------------------------------------------------------
# Section: big (narrow and odd positions at large node counts)
# --------------------------------------------------------------------------

BIG_FENS = [
    "8/8/8/4k3/8/8/4P3/4K3 w - - 0 1",          # K+P v K: narrow, deep trees
    "8/8/8/8/8/2k5/8/R3K3 w Q - 0 1",
    "q3k3/8/8/8/8/8/8/4K2Q w - - 0 1",           # checks everywhere
    "6k1/5ppp/8/8/8/8/QQQQQQ2/QQQQK3 w - - 0 1",  # many queens
    "8/8/8/8/8/k7/p6P/K7 w - - 0 1",
    "7k/8/8/8/8/8/8/K5R1 w - - 0 1",
    "r1bqkbnr/pppp1ppp/2n5/4p3/2B1P3/5Q2/PPPP1PPP/RNB1K1NR w KQkq - 4 4",
]


def section_big(rep, args):
    for family in args.families:
        rng = random.Random(fseed(args, family, 16))
        profiles = [
            {"family": family, "abilities": {"opening": 1, "vision": 1, "memory": 20}},
            {"family": family, "abilities": {"opening": 1, "memory": 1}, "talent": {"pack_level": 3}},
            {"family": family, "abilities": dict({a: 20 for a in ABILITIES}, opening=1), "talent": {"pack_level": 3},
             "personality": {"aggression": 200, "contempt": 200}},
            {"family": family, "referee": True, "talent": {"pack_level": 3}},
        ]
        e = fresh(args.engine, f"big-{family}")
        try:
            for profile in profiles:
                e.configure(profile=profile, seed=rng.randrange(2**64), base_budget=20000, node_clock=False)
                for f in rng.sample(BIG_FENS, 3):
                    pos = (f, [])
                    n = rng.choice([1000000, 2000000])
                    go = f"nodes {n}"
                    try:
                        s = e.search(pos, go, timeout=300)
                    except EngineProblem as ex:
                        rep.fail(f"{family}: engine died or hung at a large node count",
                                 f"{ex} :: {repro(profile, pos, go, None, 20000, False)}")
                        e.close()
                        e = fresh(args.engine, f"big-{family}")
                        continue
                    where = lambda: repro(profile, pos, go, None, 20000, False)
                    check_search(rep, s, pos, profile, n, where, base=20000)
                    if s.nodes is not None and not s.book and board_of(pos).legal_moves.count() > 1:
                        rep.check(s.nodes == n or s.strings.get("stop") == "depth",
                                  f"{family}: budget not used in full and no stop=depth",
                                  lambda: f"nodes {s.nodes} of {n} stop={s.strings.get('stop')} :: {where()}")
                    rep.seen(f"big {family} depth {s.depth} stop={s.strings.get('stop')}")
            rep.check(not e.stderr_text().strip(), f"{family}: engine wrote to stderr", e.stderr_text())
        finally:
            e.close()
        print(f"  big: {family} done", flush=True)


# --------------------------------------------------------------------------
# Section: mctspack (share of the MCTS pack verification)
# --------------------------------------------------------------------------


def section_mctspack(rep, args):
    """docs/engine-interface.md 18 and docs/m3-families.md 7.14: the root
    verification gets at most 1/4 of the move's nodes, the tree
    verification is lowered whenever it exceeds 50% at a 1024-node check,
    and the playouts keep at least 3/4 of the allowance (MCTS must not turn
    into an alpha-beta root search). So verifynodes stays near or below
    75% of the nodes, and a move of 10,000 nodes or more finishes playouts."""
    if "mcts" not in args.families:
        print("  mctspack: skipped (mcts not among --families)")
        return
    rng = random.Random(fseed(args, "mcts", 17))
    positions = []
    while len(positions) < max(8, args.profiles):
        line = game_line(rng, rng.choice([20, 26, 30, 36, 44]))
        b = board_of((None, line))
        if not b.is_game_over() and b.legal_moves.count() > 15:
            positions.append((None, line))
    e = fresh(args.engine, "mctspack")
    try:
        for pack in (1, 2, 3):
            profile = {"family": "mcts", "abilities": {"opening": 1}, "talent": {"pack_level": pack}}
            for n in (10000, 20000, 40000):
                worst = 0
                fewest = None
                for pos in positions:
                    e.configure(profile=profile, seed=1, base_budget=20000, node_clock=False)
                    go = f"nodes {n}"
                    s = e.search(pos, go)
                    where = lambda: repro(profile, pos, go, 1, 20000, False)
                    check_search(rep, s, pos, profile, n, where, base=20000)
                    v = as_int(s.strings.get("verifynodes")) or 0
                    pl = as_int(s.strings.get("playouts")) or 0
                    share = v * 1000 // max(1, s.nodes or 1)
                    worst = max(worst, share)
                    fewest = pl if fewest is None else min(fewest, pl)
                    rep.check(share <= 800, "mcts: pack verification uses more than 80% of the move's nodes",
                              lambda: f"verifynodes {v} of {s.nodes}, playouts {pl}, {s.strings.get('rootverify')} "
                                      f"root rounds :: {where()} | position {board_of(pos).fen()}")
                    rep.check(pl >= 1, "mcts: no playout finished in a move of 10,000 nodes or more",
                              lambda: f"verifynodes {v} of {s.nodes} :: {where()} | position {board_of(pos).fen()}")
                print(f"  mctspack: pack {pack} nodes {n}: largest verification share {worst / 10:.1f}%, "
                      f"fewest playouts {fewest}", flush=True)
    finally:
        e.close()


# --------------------------------------------------------------------------
# Section: stop and wall clock
# --------------------------------------------------------------------------


def section_stop(rep, args):
    for family in args.families:
        rng = random.Random(fseed(args, family, 11))
        positions = random_positions(rng, 8, max_plies=60)
        profiles = [
            {"family": family, "abilities": {"opening": 20}},
            {"family": family, "abilities": {"opening": 1, "focus": 3, "vision": 4}},
            {"family": family, "talent": {"stage": 3, "pack_level": 3}},
            {"family": family, "referee": True, "talent": {"pack_level": 2}},
            fam_profile(rng, family),
        ]
        e = fresh(args.engine, f"stop-{family}")
        try:
            for profile in profiles:
                for clock in (False, True):
                    e.configure(profile=profile, seed=rng.randrange(2**64), base_budget=20000, node_clock=clock)
                    for pos in rng.sample(positions, 3):
                        legal = [m.uci() for m in board_of(pos).legal_moves]
                        go = rng.choice(["infinite", "nodes 2000000000", "depth 60", "infinite"])
                        e.position(pos)
                        e.send("go " + go)
                        time.sleep(rng.choice([0.0, 0.01, 0.05, 0.2]))
                        early = []
                        if rng.random() < 0.5:
                            e.send("isready")
                            t0 = time.monotonic()
                            early = e.read_until(lambda l: l == "readyok", 10)[:-1]
                            rep.check(time.monotonic() - t0 < 3.0, f"{family}: isready during a search took > 3 s",
                                      repro(profile, pos, go, None, 20000, clock))
                        t0 = time.monotonic()
                        e.send("stop")
                        try:
                            if any(l.startswith("bestmove") for l in early):
                                s = Search(early)
                            else:
                                s = Search(early + e.read_until(lambda l: l.startswith("bestmove"), 20))
                        except EngineProblem as ex:
                            rep.fail(f"{family}: no bestmove after stop",
                                     f"{ex} :: {repro(profile, pos, go, None, 20000, clock)}")
                            e.close()
                            e = fresh(args.engine, f"stop-{family}")
                            e.configure(profile=profile, base_budget=20000, node_clock=clock)
                            continue
                        took = time.monotonic() - t0
                        where = lambda: repro(profile, pos, go, None, 20000, clock, f"(stop answered after {took:.2f}s)")
                        rep.check(took < 5.0, f"{family}: stop took more than 5 s", where)
                        rep.check(s.bestmove in legal, f"{family}: illegal bestmove after stop", where)
                        rep.check(not [n for n in s.notes if "internal error" in n], f"{family}: internal error after stop",
                                  lambda: f"{s.notes} :: {where()}")
                        rep.check(s.final is not None and s.lines[-2] == s.final,
                                  f"{family}: no final info line before bestmove after stop", where)
                        if s.pv:
                            rep.check(s.pv[0] == s.bestmove, f"{family}: pv does not start with bestmove after stop",
                                      where)
            for profile in profiles[:4]:
                e.configure(profile=profile, seed=3, base_budget=20000, node_clock=False)
                for pos in rng.sample(positions, 3):
                    legal = [m.uci() for m in board_of(pos).legal_moves]
                    for go, limit in (("movetime 100", 0.6), ("wtime 1500 btime 1500 winc 0 binc 0", 0.6),
                                      ("wtime 40 btime 40", 0.5), ("movetime 1", 0.5)):
                        t0 = time.monotonic()
                        s = e.search(pos, go, timeout=30)
                        took = time.monotonic() - t0
                        where = lambda: repro(profile, pos, go, None, 20000, False, f"(took {took:.2f}s)")
                        rep.check(took < limit, f"{family}: wall-clock search overran its time", where)
                        rep.check(s.bestmove in legal, f"{family}: illegal bestmove in a wall-clock search", where)
                        rep.check(not [n for n in s.notes if "internal error" in n],
                                  f"{family}: internal error in a wall-clock search", lambda: f"{s.notes} :: {where()}")
            rep.check(not e.stderr_text().strip(), f"{family}: engine wrote to stderr", e.stderr_text())
        finally:
            e.close()
        # isready while a node-limited search runs changes nothing.
        profile = fam_profile(rng, family)
        profile["abilities"]["opening"] = 1
        script = [(pos, f"nodes {rng.choice([5000, 20000, 40000])}") for pos in positions[:5]]
        a = fresh(args.engine, "calm")
        b = fresh(args.engine, "busy")
        try:
            for x in (a, b):
                x.configure(profile=profile, seed=7, base_budget=20000, node_clock=False)
            t1 = run_script(a, script)
            t2 = []
            for pos, go in script:
                b.position(pos)
                b.send("go " + go)
                for _ in range(25):
                    b.send("isready")
                    time.sleep(rng.choice([0.0, 0.001, 0.003]))
                lines = []
                readies = 0
                while True:
                    lines += b.read_until(lambda l: l.startswith("bestmove") or l == "readyok", 60)
                    readies = sum(1 for l in lines if l == "readyok")
                    if any(l.startswith("bestmove") for l in lines) and readies >= 25:
                        break
                t2.append(Search([l for l in lines if l != "readyok"]))
            rep.check(same(t1, t2), f"{family}: isready during node-limited searches changes the output",
                      lambda: f"{first_diff(t1, t2)} :: Profile={json.dumps(profile)}")
        finally:
            a.close()
            b.close()
        print(f"  stop: {family} done", flush=True)


# --------------------------------------------------------------------------
# Section: eof (end of input during and before searches)
# --------------------------------------------------------------------------


def piped(engine, text, timeout=300):
    import subprocess
    t0 = time.monotonic()
    p = subprocess.run([engine], input=text.encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       timeout=timeout)
    out = p.stdout.decode("utf-8", "replace").splitlines()
    return p.returncode, [m2.NPS_TIME.sub("", l) for l in out], p.stderr.decode("utf-8", "replace"), \
        time.monotonic() - t0


def section_eof(rep, args):
    """A piped script without `quit`: every command is still executed, a
    search above 2^20 nodes is cut at 2^20 nodes by node count, so the same
    script prints the same output every run; `quit` during a search ends the
    process at once."""
    mid = "r2q1rk1/pp2bppp/2n1bn2/3p4/3P4/2NBBN2/PP3PPP/R2Q1RK1 w - - 4 11"
    end = "8/8/4k3/8/8/3K4/8/R7 b - - 0 1"
    for family in args.families:
        for prof in ({"family": family, "abilities": {"opening": 1}},
                     {"family": family, "abilities": {"opening": 1}, "talent": {"pack_level": 2}},
                     {"family": family, "referee": True}):
            script = (f"uci\nsetoption name Profile value {json.dumps(prof)}\nucinewgame\n"
                      f"position fen {mid}\ngo nodes 3000000\nposition fen {end}\ngo infinite\n"
                      f"position startpos moves e2e4\ngo depth 40\nposition fen {mid}\ngo nodes 5000\n")
            runs = []
            for _ in range(2):
                try:
                    runs.append(piped(args.engine, script))
                except Exception as ex:  # timeout
                    rep.fail(f"{family}: piped script without quit did not end", f"{ex} :: {json.dumps(prof)}")
                    runs = []
                    break
            if len(runs) < 2:
                continue
            (c1, o1, e1, t1), (c2, o2, e2, t2) = runs
            where = f"Profile={json.dumps(prof)} script {script!r}"
            rep.check(c1 == 0 and c2 == 0 and not e1.strip(), f"{family}: piped script exit code or stderr",
                      f"codes {c1} {c2} stderr {e1[-300:]} :: {where}")
            rep.check(o1 == o2, f"{family}: the same piped script printed different output",
                      lambda: f"{[(a, b) for a, b in zip(o1, o2) if a != b][:1]} :: {where}")
            best = [l for l in o1 if l.startswith("bestmove")]
            rep.check(len(best) == 4, f"{family}: piped script did not answer every go", f"{best} :: {where}")
            finals = []
            last = None
            for l in o1:
                if l.startswith("info depth") or l.startswith("info score"):
                    last = l
                if l.startswith("bestmove"):
                    finals.append(last)
                    last = None
            for k, cap in ((0, 3000000), (1, None), (2, None), (3, 5000)):
                if k >= len(finals) or finals[k] is None:
                    continue
                t = finals[k].split()
                n = int(t[t.index("nodes") + 1])
                rep.check(n <= (cap or 2**20) + (0 if cap == 5000 else 2**16),
                          f"{family}: search after the end of input not bounded", f"go #{k}: {finals[k]} :: {where}")
            rep.check(any("input ended" in l for l in o1), f"{family}: no 'input ended' note", where)
        # quit while searching
        e = fresh(args.engine, f"quit-{family}")
        try:
            e.configure(profile={"family": family, "abilities": {"opening": 1}, "talent": {"pack_level": 3}})
            e.position((mid, []))
            e.send("go infinite")
            time.sleep(0.2)
            t0 = time.monotonic()
            e.send("quit")
            try:
                e.proc.wait(timeout=10)
            except Exception:
                pass
            took = time.monotonic() - t0
            rep.check(e.proc.poll() == 0 and took < 3.0, f"{family}: quit during a search did not end the process",
                      f"code {e.proc.poll()} after {took:.2f}s")
        finally:
            e.close()
        print(f"  eof: {family} done", flush=True)


# --------------------------------------------------------------------------
# Section: selfplay (mixed families)
# --------------------------------------------------------------------------


def make_game(rng, index, openings, bases, families, mults=(0.7, 1.0, 1.0, 1.4, 2.0, 4.0, 16.0)):
    base = rng.choice(bases)
    players = []
    for _ in range(2):
        profile = fam_profile(rng, rng.choice(families))
        mult = rng.choice(mults)
        players.append({"profile": profile, "mult": mult})
    if openings and rng.random() < 0.7:
        fen = rng.choice(openings)
    else:
        board = chess.Board()
        for _ in range(rng.choice([0, 2, 4, 6])):
            legal = list(board.legal_moves)
            if not legal:
                break
            board.push(rng.choice(legal))
        fen = chess.Board().fen() if board.is_game_over() else board.fen()
    return {"index": index, "base": base, "seed": rng.randrange(2**63), "fen": fen, "players": players,
            "draw_scores": [rng.choice([0, 0, 0, -30, 25]), rng.choice([0, 0, 0, -30, 25])],
            "max_plies": rng.choice([160, 240, 320])}


def game_tag(game, moves):
    return (f"game {game['index']} (seed {game['seed']}, B {game['base']}, fen {game['fen']}) ply {len(moves)} "
            f"white={json.dumps(game['players'][0]['profile'])} black={json.dumps(game['players'][1]['profile'])} "
            f"mult={[p['mult'] for p in game['players']]} DrawScore={game['draw_scores']} moves {' '.join(moves)}")


def play_game(rep, engines, game, engine_path):
    own = engines is None
    if own:
        engines = [fresh(engine_path, f"g{game['index']}w"), fresh(engine_path, f"g{game['index']}b")]
    record = []
    try:
        board = chess.Board(game["fen"])
        state = []
        for side in (0, 1):
            pl = game["players"][side]
            eff = effective(pl["profile"])
            b = int(30 * game["base"] * pl["mult"])
            inc = int(game["base"] * pl["mult"] / 2)
            state.append({"eff": eff, "rem": b, "inc": inc, "base": b, "last": None, "plan": None, "age": None,
                          "own": 0})
            notes = engines[side].configure(profile=pl["profile"], seed=game["seed"], base_budget=game["base"],
                                            node_clock=True, draw_score=game["draw_scores"][side], hash_mb=16)
            rep.check(not notes, "notes while configuring a valid profile", f"{notes}")
        moves = []
        result = "ply cap"
        while len(moves) < game["max_plies"]:
            if board.is_game_over(claim_draw=True):
                result = board.result(claim_draw=True)
                break
            side = 0 if board.turn == chess.WHITE else 1
            st = state[side]
            profile = game["players"][side]["profile"]
            family = profile["family"]
            go = f"wtime {state[0]['rem']} btime {state[1]['rem']} winc {state[0]['inc']} binc {state[1]['inc']}"
            pos = (game["fen"], list(moves))
            s = engines[side].search(pos, go, timeout=180)
            cap = allowance(st["rem"], st["inc"], st["eff"]["budget_habit"])
            expect_book = len(moves) // 2 < book_moves(st["eff"]["opening"]) and cap != 0
            where = lambda: f"{go} (allowance {cap}) :: {game_tag(game, moves)}"
            ok = check_search(rep, s, pos, profile, cap, where, expect_book=expect_book, base=game["base"])
            if s.bestmove is None or chess.Move.from_uci(s.bestmove) not in board.legal_moves:
                result = "illegal move"
                break
            nodes = s.nodes or 0
            rep.check(nodes <= st["rem"], f"{family}: reported nodes above the remaining budget (loss on budget)",
                      lambda: f"nodes {nodes} remaining {st['rem']} :: {where()}")
            n_legal = board.legal_moves.count()
            if not s.book and ok:
                if n_legal == 1:
                    rep.check(nodes <= max(cap // 4, min(cap, 1)), f"{family}: single reply above a quarter",
                              lambda: f"nodes {nodes} :: {where()}")
                else:
                    rep.check(nodes == cap or s.strings.get("stop") == "depth",
                              f"{family}: move did not use its allowance and did not say stop=depth",
                              lambda: f"nodes {nodes} stop={s.strings.get('stop')} :: {where()}")
                e = st["eff"]
                score_p = st["last"] is not None and st["last"] <= e["tilt"]
                budget_p = st["rem"] * 5 < st["base"]
                want = None
                if e["mental"] < 20 and (score_p or budget_p):
                    want = "score+budget" if score_p and budget_p else ("score" if score_p else "budget")
                rep.check(s.strings.get("tilt") == want, f"{family}: tilt info string differs from the documented rule",
                          lambda: f"tilt={s.strings.get('tilt')} expected {want} (last own score {st['last']}, "
                                  f"remaining {st['rem']} of base {st['base']}) :: {where()}")
            if family == "planner" and "plan" in s.strings:
                plan = s.strings["plan"]
                change = s.strings.get("planchange")
                age = as_int(s.strings.get("planage"))
                if st["own"] == 0:
                    rep.check(change == ("1" if plan != "none" else "0"),
                              "planner: planchange of the first own move", lambda: f"{s.notes} :: {where()}")
                else:
                    rep.check(change == ("1" if plan != st["plan"] else "0"),
                              "planner: planchange differs from the change of plan",
                              lambda: f"previous {st['plan']} now {s.notes} :: {where()}")
                if plan != "none" and change == "1":
                    rep.check(age == 0, "planner: a newly chosen plan with planage != 0",
                              lambda: f"{s.notes} :: {where()}")
                if plan != "none" and change == "0" and st["age"] is not None and st["own"] > 0:
                    rep.check(age == st["age"] + 1, "planner: planage did not advance by one",
                              lambda: f"previous age {st['age']} now {s.notes} :: {where()}")
                st["plan"] = plan
                st["age"] = age
            st["own"] += 1
            if s.score is not None:
                kind, value = s.score
                st["last"] = value if kind == "cp" else (30000 if value > 0 else -30000)
            record.append((s.bestmove, nodes, s.score, tuple(s.norm)))
            st["rem"] = st["rem"] - nodes + st["inc"]
            board.push_uci(s.bestmove)
            moves.append(s.bestmove)
        for eng in engines:
            err = eng.stderr_text()
            rep.check(not err.strip(), "engine wrote to stderr during a game", lambda: f"{err} :: {game_tag(game, moves)}")
        return record, result, len(moves)
    finally:
        if own:
            for eng in engines:
                eng.close()


def section_selfplay(rep, args):
    rng = random.Random(args.seed * 1000 + 9)
    openings = []
    path = os.path.join(ROOT, "data", "openings-provisional.json")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        items = data.get("openings", data) if isinstance(data, dict) else data
        for item in items:
            fen = item.get("fen") if isinstance(item, dict) else item
            if isinstance(fen, str):
                try:
                    if chess.Board(fen).is_valid():
                        openings.append(fen)
                except ValueError:
                    pass
    except (OSError, ValueError):
        pass
    bases = [int(b) for b in args.bases.split(",") if b.strip()]
    mults = [float(m) for m in args.mults.split(",") if m.strip()]
    games = [make_game(rng, i, openings, bases, args.families, mults) for i in range(args.games)]
    replay = set(rng.sample(range(args.games), min(args.replays, args.games)))
    lock = threading.Lock()
    all_engines = []
    stats = {"done": 0, "plies": 0, "results": {}, "replayed": 0, "errors": 0, "families": {}}
    local = threading.local()

    def worker(game):
        if getattr(local, "engines", None) is None:
            local.engines = [fresh(args.engine, "sp-w"), fresh(args.engine, "sp-b")]
            with lock:
                all_engines.extend(local.engines)
        try:
            record, result, plies = play_game(rep, local.engines, game, args.engine)
        except EngineProblem as ex:
            rep.fail("engine died or hung during self-play", f"{ex} :: {game_tag(game, [])}")
            for eng in local.engines:
                eng.close()
            local.engines = None
            with lock:
                stats["errors"] += 1
            return
        rep.count()
        if game["index"] in replay:
            try:
                record2, _, _ = play_game(rep, None, game, args.engine)
                if record != record2:
                    k = next((i for i, (x, y) in enumerate(zip(record, record2)) if x != y),
                             min(len(record), len(record2)))
                    a = record[k] if k < len(record) else None
                    b = record2[k] if k < len(record2) else None
                    diff = None
                    if a and b:
                        diff = [(x, y) for x, y in zip(a[3], b[3]) if x != y][:1]
                    rep.fail("replay in fresh processes differs from the game in reused processes",
                             f"first difference at ply {k}: {a[:3] if a else None} v {b[:3] if b else None} {diff} :: "
                             f"{game_tag(game, [r[0] for r in record[:k]])}")
                rep.count()
                with lock:
                    stats["replayed"] += 1
            except EngineProblem as ex:
                rep.fail("engine died or hung during a replay", f"{ex} :: game {game['index']}")
        with lock:
            stats["done"] += 1
            stats["plies"] += plies
            stats["results"][result] = stats["results"].get(result, 0) + 1
            for p in game["players"]:
                f = p["profile"]["family"]
                stats["families"][f] = stats["families"].get(f, 0) + 1
            if stats["done"] % 10 == 0:
                print(f"  selfplay: {stats['done']}/{len(games)} games, {stats['plies']} plies, "
                      f"{stats['replayed']} replays, results {stats['results']}", flush=True)

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        list(pool.map(worker, games))
    for eng in all_engines:
        eng.close()
    print(f"  selfplay: {stats['done']} games, {stats['plies']} plies, {stats['replayed']} replayed, "
          f"{stats['errors']} aborted, results {stats['results']}, players by family {stats['families']}", flush=True)
    rep.check(stats["errors"] == 0 and stats["done"] == len(games), "not every self-play game finished", f"{stats}")


# --------------------------------------------------------------------------
# Section: compat (alphabeta and baseline against an older binary)
# --------------------------------------------------------------------------


def section_compat(rep, args):
    if not args.old_engine:
        print("  compat: skipped (give --old-engine <binary built from the Milestone 2 commit>)")
        return
    rng = random.Random(args.seed * 1000 + 12)
    positions = random_positions(rng, 50) + [(f, []) for f in SPECIAL_FENS + TERMINAL_FENS + WEIRD_FENS[:8]]
    positions = [p for p in positions if board_of(p).is_valid()]
    pairs = [("old", args.old_engine)]
    if args.m1_engine:
        pairs.append(("m1", args.m1_engine))
    # The uci banner and the option list (Milestone 1 had no BaseBudget).
    for label, path in pairs[:1]:
        outs = []
        for p in (path, args.engine):
            e = m2.Engine(p, label)
            try:
                e.send("uci")
                outs.append([l for l in e.read_until(lambda l: l == "uciok", 30) if not l.startswith("id ")])
            finally:
                e.close()
        rep.check(outs[0] == outs[1], f"uci option list differs from the {label} binary", f"{outs[0]} v {outs[1]}")
    profiles = []
    for i in range(args.profiles * 2):
        profiles.append(fam_profile(rng, "alphabeta"))
    profiles += [fam_profile(rng, "alphabeta", referee=True) for _ in range(3)]
    profiles += family_fixed_profiles("alphabeta")
    baseline_profiles = ["", "{}", '{"family":"baseline"}',
                         '{"family":"baseline","name":"x","abilities":{"vision":1},"personality":{"aggression":200},'
                         '"talent":{"stage":3,"pack_level":3}}']
    for label, path in pairs:
        old = fresh(path, label)
        new = fresh(args.engine, "new")
        try:
            todo = ([(p, True) for p in profiles] if label == "old" else []) + [(p, False) for p in baseline_profiles]
            for profile, is_ab in todo:
                for clock in (False, True):
                    seed = rng.randrange(2**64)
                    base = rng.choice([100, 300, 1000, 20000])
                    draw = rng.choice([0, 0, -25, 40])
                    h = rng.choice([1, 16])
                    for e in (old, new):
                        e.configure(profile=profile, seed=seed, base_budget=base, node_clock=clock, draw_score=draw,
                                    hash_mb=h)
                    # A game-like sequence and unrelated positions, in one process.
                    line = game_line(rng, 40)
                    script = []
                    if clock:
                        script += clocked_script(rng, line, rng.choice([0, 1]), 6, base)
                    for pos in rng.sample(positions, 8 if is_ab else 12):
                        if clock:
                            rem = rng.choice([0, 1, 30, 31, 500, 20000, 600000])
                            inc = rng.choice([0, 3, 100, 5000])
                            script.append((pos, f"wtime {rem} btime {rem} winc {inc} binc {inc}"))
                        else:
                            go = rng.choice(["nodes 0", "nodes 1", "nodes 77", "nodes 1500", "nodes 20000",
                                             "depth 1", "depth 3", "nodes 3000"])
                            # No searchmoves: alphabeta honours it only since
                            # Milestone 3 (the old binary ignores it with a note).
                            script.append((pos, go))
                    for pos, go in script:
                        if rng.random() < 0.3:
                            for e in (old, new):
                                e.send("ucinewgame")
                        a = old.search(pos, go)
                        b = new.search(pos, go)
                        what = "alphabeta" if is_ab else "baseline"
                        rep.check(a.norm == b.norm, f"{what} output differs from the {label} binary",
                                  lambda: (f"{[x for x, y in zip(a.norm, b.norm) if x != y][:1]} v "
                                           f"{[y for x, y in zip(a.norm, b.norm) if x != y][:1]} :: "
                                           f"{repro(profile, pos, go, seed, base, clock, f'DrawScore={draw} Hash={h}')}"))
                        # Milestone 1 had no `eval trace` (it answers like `eval`).
                        for cmd in ("eval", "eval trace") if label == "old" else ("eval",):
                            ea = eval_lines(old, cmd)
                            eb = eval_lines(new, cmd)
                            rep.check(ea == eb, f"{what} {cmd} differs from the {label} binary",
                                      lambda: f"{ea[-1]} v {eb[-1]} :: {pos_text(pos)} Profile={profile}")
            print(f"  compat: {label} binary compared", flush=True)
        finally:
            old.close()
            new.close()


# --------------------------------------------------------------------------

# --------------------------------------------------------------------------
# Sections of the design (docs/m3-families.md 11.2): identical, speed,
# memory, convert, families
# --------------------------------------------------------------------------

SPEED_FENS = [
    "r2q1rk1/pp2bppp/2n1bn2/3p4/3P4/2NBBN2/PP3PPP/R2Q1RK1 w - - 4 11",
    "r1bq1rk1/pp2ppbp/2np1np1/8/3NP3/2N1BP2/PPPQ2PP/R3KB1R w KQ - 3 9",
    "r4rk1/1pp1qppp/p1np1n2/2b1p1B1/2B1P1b1/P1NP1N2/1PP1QPPP/R4RK1 w - - 0 10",
    "r1b2rk1/2q1b1pp/p2ppn2/1p6/3QP3/1BN1B3/PPP3PP/R4RK1 w - - 0 15",
    "2kr3r/ppp2ppp/2n1bn2/2b1p3/4P3/2NP1N2/PPP1BPPP/R1B2RK1 w - - 5 9",
    "r1bqkb1r/pppp1ppp/2n2n2/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 4 4",
    "rnbqkb1r/pp2pppp/2p2n2/3p4/2PP4/5N2/PP2PPPP/RNBQKB1R w KQkq - 2 4",
    "r2q1rk1/pp1nbppp/2p1pn2/3p1b2/2PP4/1PN1PN2/PB2BPPP/R2Q1RK1 b - - 2 9",
    "2r2rk1/pp1bqppp/2n1pn2/3p4/3P4/P1NBPN2/1P2QPPP/R4RK1 w - - 3 13",
    "r1b2rk1/ppp2ppp/2n1p3/3p2q1/3P4/3BPQ2/PPP2PPP/RN3RK1 b - - 1 10",
]


def nps_of(s):
    if not s.final:
        return None
    t = s.final.split()
    try:
        return int(t[t.index("nps") + 1])
    except (ValueError, IndexError):
        return None


def median(values):
    v = sorted(values)
    if not v:
        return None
    mid = len(v) // 2
    return v[mid] if len(v) % 2 else (v[mid - 1] + v[mid]) / 2


def speed_round(path, family, nodes, tag):
    """Median nodes per second of the standard player of `family` over the
    ten middlegames (one fresh process)."""
    e = fresh(path, tag)
    try:
        e.configure(profile={"family": family, "abilities": {"opening": 1}}, seed=1, base_budget=20000, node_clock=False)
        values = []
        for fen in SPEED_FENS:
            e.configure(newgame=True)
            s = e.search((fen, []), f"nodes {nodes}", timeout=600)
            n = nps_of(s)
            if n:
                values.append(n)
        return median(values)
    finally:
        e.close()


def section_speed(rep, args):
    """Nodes per second of every family (docs 11.2 `speed`, used by the
    CPU estimates of 12.7). Alpha-beta against --ref-engine: rounds
    alternate between the two binaries and the medians are compared; it
    must keep 98% unless the machine is busy (1-minute load average at or
    above the number of cores minus one), in which case the result is only
    a note."""
    nodes, rounds = args.speed_nodes, args.speed_rounds
    load = os.getloadavg()[0] if hasattr(os, "getloadavg") else 0.0
    busy = load >= (os.cpu_count() or 1) - 1
    for family in args.families:
        if family == "alphabeta" and args.ref_engine:
            new, ref = [], []
            for r in range(rounds):
                ref.append(speed_round(args.ref_engine, family, nodes, f"speed-ref-{r}"))
                new.append(speed_round(args.engine, family, nodes, f"speed-new-{r}"))
            m_new, m_ref = median([v for v in new if v]), median([v for v in ref if v])
            ratio = (m_new / m_ref) if m_new and m_ref else None
            print(f"  speed: alphabeta {m_new:,.0f} nps, reference {m_ref:,.0f} nps, ratio "
                  f"{'-' if ratio is None else f'{ratio:.3f}'} (load {load:.2f}{', busy: note only' if busy else ''})", flush=True)
            if not busy:
                rep.check(ratio is not None and ratio >= 0.98, "speed: alpha-beta slower than 98% of the reference binary",
                          f"{m_new} v {m_ref} nps over {rounds} rounds of {len(SPEED_FENS)} x go nodes {nodes}")
            continue
        values = [speed_round(args.engine, family, nodes, f"speed-{family}-{r}") for r in range(rounds)]
        m = median([v for v in values if v])
        rep.check(m is not None and m > 0, f"speed: {family} reported no nps", f"{values}")
        print(f"  speed: {family} {m:,.0f} nps (median of {rounds} round(s), {len(SPEED_FENS)} x go nodes {nodes}, "
              f"load {load:.2f})", flush=True)


def peak_rss_mib(pid):
    """VmHWM of a process in MiB (Linux), or None."""
    try:
        with open(f"/proc/{pid}/status", encoding="ascii") as handle:
            for line in handle:
                if line.startswith("VmHWM:"):
                    return int(line.split()[1]) / 1024.0
    except OSError:
        return None
    return None


def section_memory(rep, args):
    """Peak memory (docs 7.16 and 8.11): MCTS with Hash=16 and a long
    search stays within the tree (4 x Hash), the leaf cache and the
    verification table (Hash each) plus 32 MiB; the planner with the pack
    keeps its two tables within Hash (plus the same margin)."""
    if not os.path.exists("/proc/self/status"):
        print("  memory: skipped (no /proc)")
        return
    cases = []
    if "mcts" in args.families:
        cases.append(("mcts", {"family": "mcts", "abilities": {"opening": 1, "memory": 20}, "talent": {"pack_level": 3}},
                      64 + 16 + 16 + 32))
    if "planner" in args.families:
        cases.append(("planner", {"family": "planner", "abilities": {"opening": 1, "memory": 20}, "talent": {"pack_level": 3}},
                      16 + 32))
    for family, profile, limit in cases:
        e = fresh(args.engine, f"memory-{family}")
        try:
            e.configure(profile=profile, seed=1, base_budget=20000, node_clock=False, hash_mb=16)
            nodes = args.memory_nodes if family == "mcts" else max(1, args.memory_nodes // 10)
            s = e.search((SPEED_FENS[0], []), f"nodes {nodes}", timeout=1800)
            peak = peak_rss_mib(e.proc.pid)
            rep.check(s.nodes == nodes, f"memory: {family} did not use the node limit", f"{s.nodes} of {nodes}")
            rep.check(peak is not None and peak <= limit, f"memory: {family} peak memory above {limit} MiB",
                      f"VmHWM {peak} MiB after go nodes {nodes} at Hash 16")
            extra = s.strings.get("treebytes")
            print(f"  memory: {family} go nodes {nodes:,}: VmHWM {peak:.1f} MiB (limit {limit})"
                  + (f", treebytes {extra}" if extra else ""), flush=True)
        finally:
            e.close()


def won_endings(seed, piece, count):
    """`count` won K + `piece` v K positions, White to move, the bare king
    on one of the 16 central squares, nobody in check, no capture of the
    piece possible (fixed by `seed`)."""
    rng = random.Random(seed)
    centre = [chess.square(f, r) for f in range(2, 6) for r in range(2, 6)]
    out = []
    while len(out) < count:
        board = chess.Board(None)
        bk = rng.choice(centre)
        wk, wp = rng.sample([s for s in chess.SQUARES if s != bk], 2)
        board.set_piece_at(bk, chess.Piece(chess.KING, chess.BLACK))
        board.set_piece_at(wk, chess.Piece(chess.KING, chess.WHITE))
        board.set_piece_at(wp, chess.Piece(piece, chess.WHITE))
        board.turn = chess.WHITE
        if not board.is_valid() or chess.square_distance(wk, bk) < 2:
            continue
        if board.is_attacked_by(chess.BLACK, wp) and not board.is_attacked_by(chess.WHITE, wp):
            continue
        board.turn = chess.BLACK
        attacked = board.is_check()
        board.turn = chess.WHITE
        if attacked:
            continue
        fen = board.fen()
        if fen not in out:
            out.append(fen)
    return out


def convert_game(attacker, defender, fen, nodes, max_plies=200):
    """Plays the won ending to its end: ('mate'|'fifty'|'repetition'|
    'insufficient'|'stalemate'|'plies', plies)."""
    board = chess.Board(fen)
    moves = []
    for e in (attacker, defender):
        e.configure(newgame=True)
    while len(moves) < max_plies:
        if board.is_checkmate():
            return "mate", len(moves)
        if board.is_stalemate():
            return "stalemate", len(moves)
        if board.is_insufficient_material():
            return "insufficient", len(moves)
        if board.halfmove_clock >= 100:
            return "fifty", len(moves)
        if board.is_repetition(3):
            return "repetition", len(moves)
        e = attacker if board.turn == chess.WHITE else defender
        s = e.search((fen, moves), f"nodes {nodes}", timeout=300)
        if s.bestmove is None or chess.Move.from_uci(s.bestmove) not in board.legal_moves:
            return "illegal", len(moves)
        board.push_uci(s.bestmove)
        moves.append(s.bestmove)
    return "plies", len(moves)


def section_convert(rep, args):
    """Won K+Q v K and K+R v K endings, 10 each (docs 7.16): the family's
    standard player (focus and mental 20) at --convert-nodes per move
    against the standard alpha-beta defender, without adjudication. Since
    decision 8 (reports/m3-decisions.md) this only reports, for every
    family; MCTS's acceptance test is tools/m3_convert.py under league
    adjudication. An illegal move still fails."""
    positions = [("KQK", f) for f in won_endings(args.seed * 7 + 1, chess.QUEEN, args.convert_positions)]
    positions += [("KRK", f) for f in won_endings(args.seed * 7 + 2, chess.ROOK, args.convert_positions)]
    for family in args.families:
        attacker = fresh(args.engine, f"convert-{family}")
        defender = fresh(args.engine, "convert-defender")
        try:
            attacker.configure(profile={"family": family, "abilities": {"opening": 1, "focus": 20, "mental": 20}},
                               seed=1, base_budget=20000, node_clock=False)
            defender.configure(profile={"family": "alphabeta", "abilities": {"opening": 1}}, seed=1, base_budget=20000,
                               node_clock=False)
            tally = {}
            for kind, fen in positions:
                result, _ = convert_game(attacker, defender, fen, args.convert_nodes)
                tally.setdefault(kind, []).append(result)
                rep.check(result != "illegal", f"convert: {family} played an illegal move", fen)
            text = ", ".join(f"{k} {v.count('mate')}/{len(v)} mate" for k, v in sorted(tally.items()))
            others = {r for v in tally.values() for r in v if r != "mate"}
            print(f"  convert: {family}: {text}" + (f" (other ends: {sorted(others)})" if others else ""), flush=True)
        finally:
            attacker.close()
            defender.close()


def section_identical(rep, args):
    """The alpha-beta identity gate (docs 3.13) as this tool runs it: the
    compat section against --ref-engine (the binary of the merge base).
    --quick uses a third of the profiles. The full gate's other bundles
    (m2_repro fingerprints, the 2,000-position eval list) stay with the
    commands of 3.13."""
    if not args.ref_engine and not args.old_engine:
        print("  identical: skipped (give --ref-engine <binary of the merge base>)")
        return
    saved = (args.old_engine, args.profiles)
    args.old_engine = args.ref_engine or args.old_engine
    if args.quick:
        args.profiles = max(1, args.profiles // 3)
    try:
        section_compat(rep, args)
    finally:
        args.old_engine, args.profiles = saved


def section_families(rep, args):
    """The UCI part of the common bundle of docs 11.1 for every family in
    --families: the nodes, clock, repeat, book, referee, seed, talent and
    stop sections (each runs once per family)."""
    for name in ("nodes", "clock", "repeat", "book", "referee", "seed", "talent", "stop"):
        print(f"  families: {name}", flush=True)
        SECTIONS[name](rep, args)


SECTIONS = {
    "nodes": section_nodes,
    "clock": section_clock,
    "repeat": section_repeat,
    "referee": section_referee,
    "seed": section_seed,
    "talent": section_talent,
    "book": section_book,
    "hash": section_hash,
    "malformed": section_malformed,
    "weird": section_weird,
    "fenfuzz": section_fenfuzz,
    "colours": section_colours,
    "deep": section_deep,
    "big": section_big,
    "mctspack": section_mctspack,
    "stop": section_stop,
    "eof": section_eof,
    "selfplay": section_selfplay,
    "compat": section_compat,
    "identical": section_identical,
    "speed": section_speed,
    "memory": section_memory,
    "convert": section_convert,
}
# Sections that only run when named (they repeat other sections or need
# minutes of CPU): `--only families,speed,memory,convert,identical`.
OPT_IN = {"families", "speed", "memory", "convert", "identical"}
SECTIONS["families"] = section_families


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--engine", default=DEFAULT_ENGINE)
    ap.add_argument("--old-engine", default="", help="binary of the Milestone 2 commit (compat section)")
    ap.add_argument("--ref-engine", default="", help="binary of the merge base (identical and speed sections)")
    ap.add_argument("--quick", action="store_true", help="identical: the quick bundle")
    ap.add_argument("--speed-nodes", type=int, default=1_000_000, help="speed: go nodes per position")
    ap.add_argument("--speed-rounds", type=int, default=5, help="speed: rounds per binary")
    ap.add_argument("--memory-nodes", type=int, default=20_000_000, help="memory: go nodes of the MCTS search")
    ap.add_argument("--convert-nodes", type=int, default=20_000, help="convert: go nodes per move")
    ap.add_argument("--convert-positions", type=int, default=10, help="convert: positions per ending")
    ap.add_argument("--m1-engine", default="", help="Milestone 1 binary (compat section, baseline only)")
    ap.add_argument("--families", default=",".join(FAMILIES), help="comma-separated families")
    ap.add_argument("--only", default="", help="comma-separated sections (default: all)")
    ap.add_argument("--seed", type=int, default=20261129, help="seed of the test generator")
    ap.add_argument("--profiles", type=int, default=10, help="random profiles (or cases) per section and family")
    ap.add_argument("--fens", type=int, default=300, help="random placements per family (fenfuzz)")
    ap.add_argument("--games", type=int, default=60, help="self-play games (mixed families)")
    ap.add_argument("--replays", type=int, default=12, help="self-play games replayed in fresh processes")
    ap.add_argument("--bases", default="100,150,200,300,400,600", help="BaseBudget values of the self-play games")
    ap.add_argument("--mults", default="0.7,1,1,1.4,2,4,16", help="budget multipliers of the self-play players")
    ap.add_argument("--jobs", type=int, default=1, help="concurrent self-play games (one searching process each)")
    args = ap.parse_args()
    args.families = [f.strip() for f in args.families.split(",") if f.strip()]
    bad = [f for f in args.families if f not in FAMILIES]
    if bad:
        print(f"unknown families {bad}; available: {FAMILIES}")
        return 2
    if not os.path.isfile(args.engine):
        print(f"engine binary not found: {args.engine} (cargo build --release in engine/)")
        return 2
    with open(args.engine, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()
    print(f"engine {args.engine}\nsha256 {digest}\ngenerator seed {args.seed}\nfamilies {args.families}")
    names = [n.strip() for n in args.only.split(",") if n.strip()] or [n for n in SECTIONS if n not in OPT_IN]
    unknown = [n for n in names if n not in SECTIONS]
    if unknown:
        print(f"unknown section(s): {unknown}; available: {list(SECTIONS)}")
        return 2
    m2.validate_fens()
    rep = Report()
    for name in names:
        rep.section = name
        t0 = time.monotonic()
        print(f"\n== {name} ==", flush=True)
        try:
            SECTIONS[name](rep, args)
        except EngineProblem as ex:
            rep.fail("section aborted: engine died or hung", str(ex))
        rep.check(not m2.SLOW_QUITS, "engine did not exit within 10 s of quit", f"{m2.SLOW_QUITS[:5]}")
        rep.check(not m2.BAD_EXITS, "engine exited with a non-zero code", f"{m2.BAD_EXITS[:5]}")
        del m2.SLOW_QUITS[:], m2.BAD_EXITS[:]
        print(f"   {name}: {time.monotonic() - t0:.1f}s", flush=True)
    return rep.summary()


if __name__ == "__main__":
    sys.exit(main())
