"""The player screen (docs/m5-spectator.md 10.6, spec "기록과 통계").

Everything comes from games whose broadcast is over (`done`) and from the
player items of the gate (7.1): a game still on air, or computed but not
shown, is never read here (7.5).

    game_stats(record, side)         the per-game statistics of one side
    summary(key, players, done, book, standings, stats_of)
                                     the player page

The eleven style statistics of the spec, per game of the player:

    sacrifices      confirmed sacrifice events of the player
    plies           game length (plies)
    draw            1 for a draw
    blunders        confirmed blunder events of the player
    loss            mean referee loss of the player's own moves (pawns;
                    the spec's accuracy: lower is better; book moves left out)
    swing           standard deviation of the referee score (pawns, +-10)
    trades          trades in the game (stylestats)
    pawns_at_60     pawns on the board after game ply 60 (stylestats)
    behind_share    share of own moves played behind in material (stylestats)
    phase_budget    share of the player's searched nodes spent in the
                    opening (game plies 1-20), the middle game (21-60) and
                    the end (61-)
    crisis_share    share of own moves played with less than 10% of the
                    base budget left
"""

import math

from .. import stylestats

CLAMP_CP = 1000
CRISIS = 0.10
PHASES = (("opening", 1, 20), ("middle", 21, 60), ("end", 61, 10 ** 9))
STAT_KEYS = ("sacrifices", "plies", "draw", "blunders", "loss", "swing", "trades", "pawns_at_60", "behind_share",
             "crisis_share")
RECENT = 10


def _clamp(cp):
    return max(-CLAMP_CP, min(CLAMP_CP, int(cp)))


def game_stats(record, side):
    """The statistics of one finished game for the player on `side`."""
    moves = record.get("moves") or []
    events = record.get("events") or []
    offset = int(record.get("opening_plies") or 0)
    base = stylestats.game_statistics(record, moves, events, side, record.get("budgets"))
    own = [m for m in moves if m["side"] == side]
    losses = [m["loss_cp"] for m in own if not m.get("book") and m.get("loss_cp") is not None]
    refs = [_clamp(m["ref_cp"]) for m in moves if m.get("ref_cp") is not None]
    phase_nodes = {name: 0 for name, _lo, _hi in PHASES}
    for move in own:
        if move.get("book"):
            continue
        ply = offset + int(move["ply"])
        for name, low, high in PHASES:
            if low <= ply <= high:
                phase_nodes[name] += int(move.get("nodes") or 0)
    spent = sum(phase_nodes.values())
    budget = ((record.get("budgets") or {}).get("white" if side == "w" else "black") or {})
    crisis = None
    if budget.get("clock") == "node_clock" and budget.get("base") and own:
        limit = CRISIS * int(budget["base"])
        crisis = sum(1 for m in own if m.get("remaining") is not None and m["remaining"] < limit) / len(own)
    return {
        "sacrifices": base["sacrifices"],
        "plies": int(record.get("plies") or len(moves)),
        "draw": base["draw"],
        "blunders": sum(1 for e in events if e["kind"] == "blunder" and e.get("confirmed") and e["side"] == side),
        "loss": (sum(losses) / len(losses) / 100.0) if losses else None,
        "swing": (_pstdev(refs) / 100.0) if len(refs) >= 2 else None,
        "trades": base["trades"],
        "pawns_at_60": base["pawns_at_60"],
        "behind_share": base["behind_share"],
        "phase_budget": {k: v / spent for k, v in phase_nodes.items()} if spent else None,
        "crisis_share": crisis,
    }


def _pstdev(values):
    mean = sum(values) / len(values)
    return math.sqrt(sum((v - mean) ** 2 for v in values) / len(values))


def _mean(values):
    values = [v for v in values if v is not None]
    return (sum(values) / len(values), len(values)) if values else (None, 0)


def style_summary(per_game):
    """Means over the player's games ({stat: {"value", "games"}})."""
    out = {}
    for key in STAT_KEYS:
        value, count = _mean([g[key] for g in per_game])
        out[key] = {"value": None if value is None else round(value, 3), "games": count}
    phases = [g["phase_budget"] for g in per_game if g.get("phase_budget")]
    out["phase_budget"] = {
        "value": {name: round(sum(p[name] for p in phases) / len(phases), 3) for name, _l, _h in PHASES}
        if phases else None,
        "games": len(phases),
    }
    return out


def _points(result, side):
    if result == "1/2-1/2":
        return 0.5
    return 1.0 if (result == "1-0") == (side == "w") else 0.0


def summary(key, players, done, book, standings, stats_of):
    """The player page. `done`: the replay list entries of games whose
    broadcast is over (gid, round, white, black, result, termination,
    plies, number); `book`: the rating book of shown results; `standings`:
    the shown `standings` message; `stats_of(gid, side)`: game_stats of a
    done game (cached by the caller)."""
    player = players.get(key)
    if player is None:
        return None
    games = sorted((d for d in done if key in (d["white"], d["black"])), key=lambda d: d.get("number", 0))
    record = {"games": 0, "wins": 0, "draws": 0, "losses": 0,
              "white": {"games": 0, "points": 0.0}, "black": {"games": 0, "points": 0.0}}
    opponents = {}
    recent = []
    per_game = []
    best_swing = None
    for d in games:
        side = "w" if d["white"] == key else "b"
        other = d["black"] if side == "w" else d["white"]
        points = _points(d["result"], side)
        record["games"] += 1
        record["wins" if points == 1.0 else "draws" if points == 0.5 else "losses"] += 1
        colour = record["white" if side == "w" else "black"]
        colour["games"] += 1
        colour["points"] += points
        entry = opponents.setdefault(other, {"key": other, "games": 0, "points": 0.0})
        entry["games"] += 1
        entry["points"] += points
        recent.append({"gid": d["gid"], "round": d["round"], "side": side, "opponent": other,
                       "result": d["result"], "points": points, "termination": d.get("termination"),
                       "plies": d.get("plies")})
        stats = stats_of(d["gid"], side)
        if stats is not None:
            per_game.append(stats)
            if stats.get("swing") is not None and (best_swing is None or stats["swing"] > best_swing[0]):
                best_swing = (stats["swing"], d["gid"], other, d["result"], side)
    rival = None
    for entry in opponents.values():
        if entry["games"] < 2:
            continue
        gap = abs(entry["points"] / entry["games"] - 0.5)
        if rival is None or (gap, -entry["games"]) < (rival[0], -rival[1]["games"]):
            rival = (gap, entry)
    history = [{"gid": gid, "elo": round(value, 1)} for gid, value in (book.history.get(key) or [])]
    season = None
    for division in (standings or {}).get("divisions") or []:
        for row in division.get("rows") or []:
            if row["key"] == key:
                season = {"division": division["name"], "rank": row["rank"], "points": row["points"],
                          "played": row["played"], "elo": row["elo"]}
    return {
        "type": "player",
        "player": player,
        "elo": round(book.rating(key)),
        "record": record,
        "opponents": sorted(opponents.values(), key=lambda e: (-e["games"], e["key"])),
        "rival": None if rival is None else rival[1],
        "rating": [{"gid": None, "elo": round(book.start, 1)}] + history,
        "recent": list(reversed(recent))[:RECENT],
        "style": style_summary(per_game),
        "representative": None if best_swing is None else {
            "gid": best_swing[1], "swing": round(best_swing[0], 2), "opponent": best_swing[2],
            "result": best_swing[3], "side": best_swing[4],
        },
        "season": season,
        "history": {"declared": bool(player.get("history_declared")), "since": player.get("awakened_since")},
    }
