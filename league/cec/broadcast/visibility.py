"""The gate: the only way data reaches a screen (docs/m5-spectator.md 7).

Everything a screen receives (REST answers, WebSocket messages, poll
answers) is built by views.py from the values these functions return. The
gate works with allow-lists: a column, info-string key, event data key or
player field that is not listed here never leaves the server.

The broadcast position of a game is (phase, visible_ply, think_shown):

    always (once the game's round was introduced): the players (public
    fields), live Elo before the game, the opening (number, FEN, the
    opening set's score), both budgets computed from the job
    from "live" on: the referee's score of the start position
    up to visible_ply: the moves (allowed columns and info keys), their info
    lines, events known by then
    while the pause before move visible_ply + 1 runs: its first
    think_shown intermediate lines (never its last line, never its nodes)
    from "postgame" on: result, termination, number of plies, rating change

Never: adjudication_log, failures, errors of unshown games, wall/cpu time,
fingerprints, games.id, done_seq, when or in which order games were
computed, whether a game has been computed.
"""

# -- allow-lists ---------------------------------------------------------------------

# 1. Games: move columns and info-string keys.
MOVE_FIELDS = (
    "ply",
    "side",
    "move",
    "san",
    "fen",
    "white_cp",
    "black_cp",
    "score_cp",
    "score_mate",
    "depth",
    "nodes",
    "pv",
    "remaining",
    "book",
    "realnodes",
    "ref_cp",
    "ref_mate",
    "ref_best",
    "loss_cp",
)
INFO_KEYS = frozenset(
    (
        "family",
        "tilt",
        "style",
        "best",
        "bestcp",
        "window",
        "candidates",
        "book",
        "realnodes",
        "plan",
        "plantarget",
        "planage",
        "planchange",
        "planfit",
        "plancheck",
        "oppplan",
        "hroot",
        "hsel",
        "evalnodes",
        "playouts",
        "treenodes",
    )
)
LINE_FIELDS = ("depth", "score_cp", "score_mate", "nodes", "pv")

# 2. Events: data keys per kind (12.6). Only confirmed runner events and
# the derived events are shown; commentary lines go out with kind, ply,
# side, text and level only (never the template or the values used).
_PAIR_KEYS = ("winner", "loser", "winner_stage", "loser_stage", "winner_state", "loser_state")
EVENT_KEYS = {
    "blunder": ("loss_cp", "before_cp", "after_cp"),
    "sacrifice": ("material_drop", "before_cp", "after_cp", "quiet_after_ply"),
    "reversal": ("from_side", "lost_lead_cp", "new_lead_cp", "swing_cp", "confirmed_ply"),
    "brilliancy": ("before_cp", "after_cp", "recheck_loss_cp"),
    "dream": ("white_cp", "black_cp"),
    "budget_crisis": ("remaining", "base", "pct"),
    "plan_change": ("plan", "old_plan", "target"),
    "upset": ("elo_winner", "elo_loser", "gap"),
    "giant_kill": _PAIR_KEYS,
    "succession": _PAIR_KEYS,
    "rival_meet": ("white", "black", "white_stage", "black_stage", "white_state", "black_state"),
}
COMMENT_FIELDS = ("kind", "ply", "side", "text", "level")

# 3. Players.
ABILITY_KEYS = ("calc", "vision", "focus", "mental", "opening", "endgame", "positional", "memory", "diligence")
PERSONALITY_KEYS = ("aggression", "materialism", "structure", "trade", "contempt", "budget_habit")

# Game phases from which the result is visible.
RESULT_PHASES = ("postgame", "done")
LIVE_PHASES = ("live", "postgame", "done")


# -- positions -----------------------------------------------------------------------


class Position:
    """The broadcast position of one game (what may be shown of it)."""

    __slots__ = ("phase", "visible_ply", "think_shown")

    def __init__(self, phase="scheduled", visible_ply=0, think_shown=0):
        self.phase = phase
        self.visible_ply = int(visible_ply)
        self.think_shown = int(think_shown)

    @property
    def result_visible(self):
        return self.phase in RESULT_PHASES

    def __repr__(self):
        return f"Position({self.phase}, {self.visible_ply}, {self.think_shown})"


def game_listed(position, mode, introduced):
    """Whether a game exists for the screens at all. A game of a round
    whose intro has not started does not; in fast mode a game that is held
    back (not revealed yet) does not either (7.7). Asking for an unlisted
    game gets the same answer as asking for one that does not exist."""
    if not introduced or position is None:
        return False
    if mode == "fast" and position.phase == "scheduled":
        return False
    return True


# -- players and the source ------------------------------------------------------------


def public_player(info):
    """The player fields a screen may see (7.1). An awakened player's
    abilities are shown as 20 (spec, player screen). Talent values other
    than the stage (flaw, pack level, style window), base values, the
    profile and its hash are never sent."""
    awakened = info.stage >= 1
    abilities = {
        key: (20 if awakened else int((info.abilities or {}).get(key, 10))) for key in ABILITY_KEYS
    }
    personality = {key: int((info.personality or {}).get(key, 0)) for key in PERSONALITY_KEYS}
    return {
        "key": info.key,
        "name": info.name,
        "family": info.family,
        "personality": personality,
        "abilities": abilities,
        "awakened": awakened,
        "stage": int(info.stage),
        "state": info.state,
        "awakened_since": info.awakened_since,
        "history_declared": bool(info.history_declared),
        "division": int(info.division),
    }


def public_source(info):
    """The source description a screen may see."""
    return {
        "name": info.name,
        "label": info.label,
        "season": info.season,
        "competitions": [
            {
                "key": c.key,
                "name": c.name,
                "format": c.format,
                "rounds": c.rounds,
                "divisions": [
                    {
                        "number": d.number,
                        "name": d.name,
                        "size": d.size,
                        "zones": [{"kind": z.kind, "ranks": list(z.ranks)} for z in d.zones],
                    }
                    for d in c.divisions
                ],
            }
            for c in info.competitions
        ],
    }


# -- moves, lines, events ------------------------------------------------------------------


def public_info(extras):
    return {key: str(value) for key, value in (extras or {}).items() if key in INFO_KEYS}


def public_move(move):
    out = {key: move.get(key) for key in MOVE_FIELDS}
    out["info"] = public_info(move.get("extras"))
    return out


def public_line(line):
    return {key: line.get(key) for key in LINE_FIELDS}


def visible_moves(record, position):
    if record is None or position.phase in ("scheduled", "pregame"):
        return []
    moves = record.get("moves") or []
    return [public_move(m) for m in moves[: position.visible_ply]]


def visible_lines(record, position):
    """{ply: [line]}: every line of the shown moves, and the first
    think_shown intermediate lines of the next move."""
    if record is None or position.phase in ("scheduled", "pregame"):
        return {}
    moves = record.get("moves") or []
    out = {}
    for move in moves[: position.visible_ply]:
        if move.get("lines"):
            out[move["ply"]] = [public_line(line) for line in move["lines"]]
    nxt = position.visible_ply
    if position.phase == "live" and nxt < len(moves) and position.think_shown > 0:
        lines = (moves[nxt].get("lines") or [])[:-1]
        if lines:
            out[moves[nxt]["ply"]] = [public_line(line) for line in lines[: position.think_shown]]
    return out


def event_known_at(event):
    """The ply from which an event is known (7.4)."""
    if "at_ply" in event:
        return int(event["at_ply"])
    data = event.get("data") or {}
    if event["kind"] == "sacrifice":
        return int(data.get("quiet_after_ply") or event["ply"])
    if event["kind"] == "reversal":
        return int(data.get("confirmed_ply") or event["ply"])
    return int(event["ply"])


def _item_visible(item, position):
    """Whether a commentary item (event or line with at_ply / after_end) is
    known at the broadcast position: lines of the start from the pregame
    on, the others once their at_ply is shown, the result-bound ones once
    the result is."""
    if position.phase == "scheduled":
        return False
    if item.get("after_end"):
        return position.result_visible
    at = int(item.get("at_ply", item.get("ply", 0)))
    if position.phase == "pregame":
        return at == 0
    return at <= position.visible_ply


def visible_events(record, position):
    """Events known at the position: the confirmed runner events and the
    derived events (record["cm_events"] once the commentary was made)."""
    if record is None or position.phase == "scheduled":
        return []
    items = record.get("cm_events")
    if items is None:
        items = [
            dict(e, at_ply=event_known_at(e), after_end=False)
            for e in (record.get("events") or [])
            if e.get("confirmed") and e["kind"] in ("blunder", "sacrifice", "reversal")
        ]
    out = []
    for event in items:
        if event["kind"] not in EVENT_KEYS or not _item_visible(event, position):
            continue
        data = event.get("data") or {}
        out.append(
            {
                "ply": event["ply"],
                "kind": event["kind"],
                "side": event.get("side"),
                "data": {key: data[key] for key in EVENT_KEYS[event["kind"]] if key in data},
            }
        )
    return out


def visible_comments(record, position):
    """Commentary lines known at the position, in the order they were made."""
    if record is None or position.phase == "scheduled":
        return []
    return [
        {key: line.get(key) for key in COMMENT_FIELDS}
        for line in record.get("cm_lines") or []
        if _item_visible(line, position)
    ]


def comments_at(record, at_ply, after_end=False):
    """The lines that become known exactly when move `at_ply` is shown (or
    with the result), for the `comment` messages."""
    out = []
    for line in record.get("cm_lines") or [] if record else []:
        if bool(line.get("after_end")) != bool(after_end):
            continue
        if after_end or int(line["at_ply"]) == int(at_ply):
            out.append({key: line.get(key) for key in COMMENT_FIELDS})
    return out


# -- headers and results ----------------------------------------------------------------------


def game_header(slot, position, players, book, budgets, opening, record, round_index):
    """The game's header (7.2). `players`: {key: public player};
    `book`: RatingBook of the shown results; `budgets`: from the job;
    `opening`: {"id", "fen", "ref_cp"} from the opening set. Nothing is
    read from the stored game except what the position allows."""
    white_elo, black_elo = book.before(slot.job_id, slot.white, slot.black)
    meta = slot.job.get("meta") or {}
    header = {
        "gid": slot.job_id,
        "round": round_index,
        "division": meta.get("division"),
        "board": meta.get("board"),
        "game_no": slot.game_no,
        "white": players.get(slot.white),
        "black": players.get(slot.black),
        "elo": {"white": round(white_elo), "black": round(black_elo)},
        "opening": {"id": opening.get("id"), "fen": opening.get("fen"), "ref_cp": opening.get("ref_cp")},
        "budgets": budgets,
        "phase": position.phase,
        "start_ref_cp": None,
        "result": None,
    }
    if record is not None and position.phase in LIVE_PHASES:
        header["start_ref_cp"] = record.get("start_ref_cp")
    if record is not None and position.result_visible:
        change = book.change(slot.job_id)
        header["result"] = {
            "result": record["result"],
            "termination": record["termination"],
            "plies": record["plies"],
            "elo_change": None if change is None else round(change, 1),
        }
    return header


def shown_results(results, positions):
    """The results the standings, ratings and player screens may use:
    games whose result is visible (postgame or done)."""
    out = []
    for result in results:
        position = positions.get(result.job_id)
        if position is not None and position.result_visible:
            out.append(result)
    return out
