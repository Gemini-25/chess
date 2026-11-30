"""JSON for the screens, built from gate results only (docs/m5-spectator.md
7.1, 9.2, 9.4).

The room calls the message builders here with its in-memory games; every
builder goes through visibility.py. The REST answers are read from the
room's latest snapshot; an older finished game is read from the database
with a short read-only connection (and gated like any other).
"""

import contextlib
import json

from .. import notation
from ..elo import expected_score
from . import clock as clockmod
from . import visibility as gate
from .machine import CLOCK_TEXT

PROTOCOL = 1


def dumps(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


class ViewContext:
    """What the builders need besides the game: public players, the rating
    book of shown results, the source (job budgets, openings), the mode,
    the shown results themselves (cards), the stakes of the current round's
    matches (from the shown table) and the game the director follows."""

    def __init__(self, source, players, book, mode, shown=(), stakes=None, focus=None, settings=None):
        self.source = source
        self.players = players
        self.book = book
        self.mode = mode
        self.shown = list(shown)
        self.stakes = stakes or {}
        self.focus = focus
        self.settings = settings


# -- short notation (8.3), memoized on the in-memory move -----------------------------


def _fen_before(record, ply, fallback):
    moves = record.get("moves") or []
    if ply <= 1:
        return record.get("start_fen") or record.get("opening_fen") or fallback
    return moves[ply - 2].get("fen") or fallback


def _short(record, move, fallback=None):
    """(pv in short notation, the referee's best reply in short notation,
    short pv of each info line) of a move."""
    cached = move.get("_short")
    if cached is not None:
        return cached
    before = _fen_before(record, move["ply"], fallback)
    after = move.get("fen")
    pv = notation.short_pv_text(before, move.get("pv"))
    best = notation.short_pv_text(after, move.get("ref_best"), 1) if after else None
    lines = [notation.short_pv_text(before, line.get("pv")) for line in (move.get("lines") or [])]
    cached = (pv, best, lines)
    try:
        move["_short"] = cached
    except TypeError:
        pass
    return cached


def _san(record, move, fallback):
    """The stored SAN, or the short notation when the game has none (a
    forfeited game: the runner asks no referee for the SAN after a crash)."""
    if move.get("san"):
        return move["san"]
    board, _side = notation.parse_fen(_fen_before(record, move["ply"], fallback))
    return notation.short_move(board, move.get("move"))


def _short_move(record, public, fallback):
    move = record["moves"][public["ply"] - 1]
    pv, best, _lines = _short(record, move, fallback)
    public["pv_short"] = pv
    public["best_short"] = best
    if not public.get("san"):
        public["san"] = _san(record, move, fallback)
    return public


# -- games ---------------------------------------------------------------------------


def header(game, ctx):
    slot = game.slot
    return gate.game_header(
        slot,
        game.position,
        ctx.players,
        ctx.book,
        ctx.source.job_budgets(slot.job),
        ctx.source.opening_info(slot.job),
        game.record,
        game.round_index,
    )


def game_view(game, ctx):
    """The `game` message: everything visible of one game."""
    position = game.position
    record = game.record
    opening_fen = (game.slot.job.get("opening") or {}).get("fen")
    moves = [_short_move(record, m, opening_fen) for m in gate.visible_moves(record, position)]
    lines = {}
    for ply, shown in gate.visible_lines(record, position).items():
        _pv, _best, short = _short(record, record["moves"][int(ply) - 1], opening_fen)
        lines[str(ply)] = [dict(line, pv_short=short[i] if i < len(short) else None) for i, line in enumerate(shown)]
    view = {
        "type": "game",
        "gid": game.slot.job_id,
        "header": header(game, ctx),
        "phase": position.phase,
        "visible_ply": position.visible_ply if position.phase not in ("scheduled", "pregame") else 0,
        "moves": moves,
        "lines": lines,
        "events": gate.visible_events(record, position),
        "comments": gate.visible_comments(record, position),
        "card": card(game, ctx),
    }
    if position.phase == "done" and record is not None and ctx.settings is not None:
        view["pauses"] = replay_pauses(record, ctx.settings)
    return view


def replay_pauses(record, settings):
    """The broadcast pause before each move (6.3), for the replay's
    autoplay: a finished game only."""
    commented = {
        int(line["at_ply"]) for line in record.get("cm_lines") or [] if not line.get("after_end")
    }
    return [
        clockmod.pause_ms(move, settings, comment_before=(move["ply"] - 1) in commented and move["ply"] > 1)
        for move in record.get("moves") or []
    ]


# -- cards (11.3) -----------------------------------------------------------------------


def _score_of(result, key):
    white = result.white == key
    if result.result == "1-0":
        return 1.0 if white else 0.0
    if result.result == "0-1":
        return 0.0 if white else 1.0
    return 0.5


def _recent(shown, key, before):
    games = sorted((r for r in shown if key in (r.white, r.black) and r.number < before), key=lambda r: r.number)
    letters = {1.0: "W", 0.5: "D", 0.0: "L"}
    return [letters[_score_of(r, key)] for r in games[-5:]]


def match_score(ctx, match_key, first, second):
    """Shown points of the two players of a match."""
    points = {first: 0.0, second: 0.0}
    for result in ctx.shown:
        if result.match == match_key:
            points[result.white] = points.get(result.white, 0.0) + _score_of(result, result.white)
            points[result.black] = points.get(result.black, 0.0) + _score_of(result, result.black)
    return [points.get(first, 0.0), points.get(second, 0.0)]


def pregame_card(game, ctx):
    slot = game.slot
    white, black = slot.white, slot.black
    h2h = [r for r in ctx.shown if {r.white, r.black} == {white, black} and r.number < slot.number]
    elo_w, elo_b = ctx.book.before(slot.job_id, white, black)
    expected = expected_score(elo_w - elo_b)
    players = ctx.players
    first = None
    match_key = slot.job_id.rsplit("/", 1)[0]
    if slot.game_no > 1:
        for result in ctx.shown:
            if result.match == match_key and result.number < slot.number:
                first = {"result": result.result, "white": result.white, "black": result.black,
                         "termination": result.termination}
    stake = ctx.stakes.get(match_key)
    return {
        "kind": "pregame",
        "h2h": {
            "games": len(h2h),
            "white": sum(_score_of(r, white) for r in h2h),
            "black": sum(_score_of(r, black) for r in h2h),
        },
        "expected": [round(expected * 100), 100 - round(expected * 100)],
        "recent": {"white": _recent(ctx.shown, white, slot.number), "black": _recent(ctx.shown, black, slot.number)},
        "rival": bool((players.get(white) or {}).get("awakened") and (players.get(black) or {}).get("awakened")),
        "first_game": first,
        "stakes": None if stake is None or not stake.count else list(stake.reasons),
    }


def postgame_card(game, ctx):
    record = game.record
    slot = game.slot
    moves = record.get("moves") or []
    accuracy = {}
    for side, name in (("w", "white"), ("b", "black")):
        losses = [m.get("loss_cp") for m in moves if m["side"] == side and m.get("loss_cp") is not None]
        accuracy[name] = round(sum(losses) / len(losses) / 100.0, 2) if losses else None
    def before_cp(ply):
        return record.get("start_ref_cp") if ply <= 1 else moves[ply - 2].get("ref_cp")

    def before_mate(ply):
        return None if ply <= 1 else moves[ply - 2].get("ref_mate")

    picks = {}
    worst = None
    for move in moves:
        if move.get("book") or move.get("loss_cp") is None:
            continue
        if worst is None or move["loss_cp"] > worst.get("loss_cp", 0):
            worst = move
    if worst is not None and worst.get("loss_cp", 0) > 0:
        picks[worst["ply"]] = "loss"
    for event in gate.visible_events(record, game.position):
        if event["kind"] in ("sacrifice", "brilliancy") and event["ply"] not in picks:
            picks[event["ply"]] = event["kind"]
    decisive = []
    for ply in sorted(picks)[:3]:
        move = moves[ply - 1]
        decisive.append({
            "ply": ply, "side": move["side"], "san": move.get("san") or move.get("move"), "kind": picks[ply],
            "before": before_cp(ply), "after": move.get("ref_cp"), "loss": move.get("loss_cp"),
            "before_mate": before_mate(ply), "after_mate": move.get("ref_mate"),
            "fen": move.get("fen"), "uci": move.get("move"),
        })
    match_key = slot.job_id.rsplit("/", 1)[0]
    first, second = game.match.players if getattr(game, "match", None) is not None else (slot.white, slot.black)
    change = ctx.book.change(slot.job_id)
    return {
        "kind": "postgame",
        "accuracy": accuracy,
        "decisive": decisive,
        "elo_change": None if change is None else round(change, 1),
        "match": {"players": [first, second], "score": match_score(ctx, match_key, first, second)},
    }


def card(game, ctx):
    """The card of a game's phase: pre-game card in `pregame`, post-game
    card in `postgame` (both from shown information only)."""
    phase = game.position.phase
    if phase == "pregame":
        return pregame_card(game, ctx)
    if phase == "postgame" and game.record is not None:
        return postgame_card(game, ctx)
    return None


def move_message(game, ply, due_ms, t_ms):
    """`move`: the move `ply` (just revealed) of a game."""
    move = game.record["moves"][ply - 1]
    public = gate.public_move(move)
    side = public["side"]
    budgets = game.budgets
    opening_fen = (game.slot.job.get("opening") or {}).get("fen")
    pv_short, best_short, lines_short = _short(game.record, move, opening_fen)
    return {
        "type": "move",
        "gid": game.slot.job_id,
        "ply": ply,
        "side": side,
        "uci": public["move"],
        "san": public["san"] or _san(game.record, move, opening_fen),
        "fen": public["fen"],
        "ref": {"cp": public["ref_cp"], "mate": public["ref_mate"], "best": public["ref_best"]},
        "own": {"cp": public["score_cp"], "mate": public["score_mate"]},
        "wcp": public["white_cp"],
        "bcp": public["black_cp"],
        "depth": public["depth"],
        "nodes": public["nodes"],
        "pv": public["pv"],
        "pv_short": pv_short,
        "best_short": best_short,
        "remaining": public["remaining"],
        "base": budgets["white" if side == "w" else "black"]["base"],
        "book": public["book"],
        "realnodes": public["realnodes"],
        "loss": public["loss_cp"],
        "info": public["info"],
        "lines": [
            dict(gate.public_line(line), pv_short=lines_short[i] if i < len(lines_short) else None)
            for i, line in enumerate(move.get("lines") or [])
        ],
        "due": due_ms,
        "t": t_ms,
    }


def think_message(game, index):
    """`think`: intermediate line `index` (0-based) of the next move. The
    move's node total and its last line are never in here."""
    ply = game.position.visible_ply + 1
    move = game.record["moves"][ply - 1]
    line = gate.public_line((move.get("lines") or [])[index])
    opening_fen = (game.slot.job.get("opening") or {}).get("fen")
    short = _short(game.record, move, opening_fen)[2]
    return {
        "type": "think",
        "gid": game.slot.job_id,
        "ply": ply,
        "side": move["side"],
        "line": index,
        "depth": line["depth"],
        "cp": line["score_cp"],
        "mate": line["score_mate"],
        "nodes": line["nodes"],
        "pv": line["pv"],
        "pv_short": short[index] if index < len(short) else None,
    }


def comment_message(game, line):
    """`comment`: a commentary line that just became known."""
    out = {"type": "comment", "gid": game.slot.job_id}
    out.update(line)
    return out


def phase_message(game, ctx):
    return {
        "type": "phase",
        "gid": game.slot.job_id,
        "phase": game.position.phase,
        "header": header(game, ctx),
        "card": card(game, ctx),
    }


def board_message(game, ply, comment=None):
    move = game.record["moves"][ply - 1]
    out = {
        "type": "board",
        "gid": game.slot.job_id,
        "ply": ply,
        "uci": move["move"],
        "fen": move["fen"],
        "ref_cp": move.get("ref_cp"),
        "ref_mate": move.get("ref_mate"),
        "check": bool(move.get("san") and move["san"][-1:] in ("+", "#")),
    }
    if comment is not None:
        out["comment"] = comment
    return out


def board_entry(game, ctx):
    """One game on the multi-board view (no length, no future)."""
    position = game.position
    fen = None
    last = None
    ref_cp = None
    ref_mate = None
    check = False
    if game.record is not None and position.phase not in ("scheduled", "pregame") and position.visible_ply:
        move = game.record["moves"][position.visible_ply - 1]
        fen, last, ref_cp, ref_mate = move["fen"], move["move"], move.get("ref_cp"), move.get("ref_mate")
        check = bool(move.get("san") and move["san"][-1:] in ("+", "#"))
    elif position.phase != "scheduled" or ctx.mode == "watch":
        fen = ctx.source.opening_info(game.slot.job).get("fen")
    comments = gate.visible_comments(game.record, position) if game.record is not None else []
    return {
        "gid": game.slot.job_id,
        "white": game.slot.white,
        "black": game.slot.black,
        "game_no": game.slot.game_no,
        "phase": position.phase,
        "ply": position.visible_ply if position.phase not in ("scheduled", "pregame") else 0,
        "fen": fen,
        "last": last,
        "check": check,
        "ref_cp": ref_cp,
        "ref_mate": ref_mate,
        "comment": comments[-1]["kind"] if comments else None,
        "result": game.record["result"] if position.result_visible and game.record else None,
    }


def round_message(rnd, ctx, stakes=None):
    """`round`: the matches of an introduced round with shown results."""
    stakes = stakes if stakes is not None else ctx.stakes
    matches = []
    for match, games in rnd.matches:
        entries = [board_entry(game, ctx) for game in games]
        stake = (stakes or {}).get(match.key)
        matches.append(
            {
                "key": match.key,
                "division": match.division,
                "board": match.board,
                "players": list(match.players),
                "games": entries,
                "score": match_score(ctx, match.key, match.players[0], match.players[1]),
                "stakes": None if stake is None or not stake.count
                else {"players": list(stake.players), "reasons": list(stake.reasons)},
            }
        )
    return {
        "type": "round",
        "index": rnd.index,
        "label": rnd.round.label,
        "competition": rnd.round.competition,
        "phase": rnd.phase,
        "matches": matches,
    }


def multi_message(rnd, ctx):
    boards = []
    if rnd is not None:
        for match, games in rnd.matches:
            current = next((g for g in games if g.position.phase != "done"), games[-1])
            entry = board_entry(current, ctx)
            entry.update({
                "match": match.key, "division": match.division, "board": match.board,
                "players": list(match.players),
                "score": match_score(ctx, match.key, match.players[0], match.players[1]),
            })
            if not gate.game_listed(current.position, ctx.mode, True):
                entry.update({"fen": None, "last": None, "ref_cp": None, "ref_mate": None, "comment": None,
                              "gid": None, "phase": "waiting"})
            boards.append(entry)
    return {"type": "multi", "round": None if rnd is None else rnd.index, "boards": boards,
            "focus": ctx.focus}


def standings_message(table, book, shown, label):
    """`standings`: per division rows (with live Elo), cross table, zones,
    and what is counted ("3라운드까지, 4라운드는 끝난 6판 반영")."""
    divisions = []
    for division in table.divisions:
        rows = []
        for row in division["rows"]:
            out = {k: row[k] for k in ("key", "rank", "tied", "zone", "played", "wins", "draws", "losses",
                                        "points", "h2h", "sb", "recent")}
            out["elo"] = round(book.rating(row["key"]))
            rows.append(out)
        divisions.append(
            {"number": division["number"], "name": division["name"], "rows": rows, "cross": division["cross"],
             "zones": division["zones"]}
        )
    return {"type": "standings", "divisions": divisions, "counted": len(shown), "scope": label}


def state_message(room):
    clock = room.clock_state()
    rnd = room.round
    return {
        "type": "state",
        "mode": room.mode,
        "clock": clock,
        "clock_text": CLOCK_TEXT[clock],
        "round": {
            "index": room.round_index,
            "count": room.round_count,
            "label": None if rnd is None else rnd.round.label,
            "phase": room.round_phase(),
        },
        "viewers": room.viewer_count,
        "source": room.source_label,
    }


def control_message(room):
    """Only for screens with control rights: computing progress (counts
    only), errors (counts only), warnings, concurrency."""
    ready, needed = room.compute_progress()
    return {
        "type": "control",
        "compute": {"ready": ready, "needed": needed},
        "errors": room.error_counts(),
        "warnings": list(room.warnings),
        "jobs": room.jobs,
        "paused": room.paused,
        "mode": room.mode,
        "started": room.started,
        "finished": room.finished,
        "skipping": room.skip_round is not None or room.fast_until is not None,
    }


# -- reading older games -------------------------------------------------------------------


def archived_game(db_path, run_id, job_id, slot, ctx, round_index):
    """A finished game of an earlier round, read with a short read-only
    connection and gated as a finished game."""
    from ..store import Store
    from .state import attach_commentary

    with contextlib.closing(Store(db_path, readonly=True)) as store:
        row = store.db.execute("SELECT id FROM games WHERE run_id = ? AND job_id = ?", (run_id, job_id)).fetchone()
        if row is None:
            return None
        record = store.load_game(row["id"])
        attach_commentary(store, row["id"], record)

    class _Done:
        pass

    game = _Done()
    game.slot = slot
    game.match = None
    game.position = gate.Position("done", record["plies"], 0)
    game.record = record
    game.round_index = round_index
    return game_view(game, ctx)
