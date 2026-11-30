"""Commentary events (docs/m5-spectator.md 12.1, 12.2): pure functions of a
game record and its context.

The runner already stores three kinds in `events` (blunder, sacrifice,
reversal; the confirmed ones count). Eight more are derived here from the
stored values and kept in `derived_events`:

    brilliancy     an unconfirmed blunder candidate whose re-check found no
                   loss (recheck_loss_cp <= 0)
    dream          after a move both players think they are at least a pawn
                   ahead (white_cp >= 100 and black_cp <= -100, both White's
                   view); again only after the condition was broken for 10
                   plies in a row
    budget_crisis  the remaining budget after a move falls below 10% of
                   that side's base for the first time
    plan_change    a planner move with planchange = 1 whose previous own
                   plan was another plan (not none)
    upset          the winner's live Elo before the game was 200 or more
                   below the loser's
    giant_kill     a player who is not awakened beats an awakened one
    rival_meet     both players are awakened (known before the game)
    succession     an awakened winner beats, for the first time, a player
                   who awakened earlier and now declines or is back to normal

Progress lines are not events: game_start, book_end (a side's first move
out of its opening knowledge), plan_pick (a planner's first plan),
plan_overruled (the plan check overruled the plan), result.

Every item carries `at_ply` (known once that many moves are shown) and
`after_end` (known only from the result). Values only use moves up to
`at_ply`, so a record cut at ply k gives the same items with at_ply <= k.
"""

import dataclasses

RUNNER_KINDS = ("blunder", "sacrifice", "reversal")
DERIVED_KINDS = (
    "brilliancy", "dream", "budget_crisis", "plan_change", "upset", "giant_kill", "rival_meet", "succession",
)
EVENT_KINDS = RUNNER_KINDS + DERIVED_KINDS
PROGRESS_KINDS = ("game_start", "book_end", "plan_pick", "plan_overruled", "result")
# Order of items that share a ply.
KIND_ORDER = {
    kind: index
    for index, kind in enumerate(
        ("game_start", "rival_meet", "book_end", "plan_pick", "plan_overruled", "plan_change", "budget_crisis",
         "dream", "blunder", "brilliancy", "sacrifice", "reversal", "result", "upset", "giant_kill", "succession")
    )
}

DREAM_CP = 100
DREAM_REARM_PLIES = 10
BUDGET_CRISIS_PERMILLE = 100
UPSET_GAP = 200


@dataclasses.dataclass
class GameContext:
    """What detection and the text need besides the record.

    white, black: public player dicts (key, name, family, personality,
    stage, state, awakened_since). elo: (White, Black) live Elo before the
    game. budgets: {"white": {"base", "inc"}, "black": ...}. first_win:
    callable(winner key, loser key) -> True when the winner never beat the
    loser before this game. seed: the game seed. opening_fen: start FEN.
    """

    white: dict
    black: dict
    elo: tuple
    budgets: dict
    seed: int
    opening_fen: str
    first_win: object = None

    def player(self, side):
        return self.white if side == "w" else self.black


def known_at(event):
    """The ply from which a runner event is known (7.4)."""
    data = event.get("data") or {}
    if event["kind"] == "sacrifice":
        return int(data.get("quiet_after_ply") or event["ply"])
    if event["kind"] == "reversal":
        return int(data.get("confirmed_ply") or event["ply"])
    return int(event["ply"])


def _item(kind, ply, at_ply, side, data, after_end=False):
    return {"kind": kind, "ply": int(ply), "at_ply": int(at_ply), "after_end": bool(after_end), "side": side,
            "data": data}


def _num(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def runner_events(record):
    """The confirmed runner events as items."""
    out = []
    for event in record.get("events") or []:
        if event["kind"] in RUNNER_KINDS and event.get("confirmed"):
            out.append(_item(event["kind"], event["ply"], known_at(event), event.get("side"),
                             dict(event.get("data") or {})))
    return out


def brilliancies(record):
    out = []
    for event in record.get("events") or []:
        if event["kind"] != "blunder" or event.get("confirmed"):
            continue
        data = event.get("data") or {}
        loss = _num(data.get("recheck_loss_cp"))
        if data.get("rechecked") and loss is not None and loss <= 0:
            out.append(_item("brilliancy", event["ply"], event["ply"], event.get("side"), {
                "before_cp": data.get("before_cp"), "after_cp": data.get("after_cp"), "recheck_loss_cp": loss,
            }))
    return out


def dreams(moves):
    out = []
    armed = True
    broken = 0
    for move in moves:
        white, black = move.get("white_cp"), move.get("black_cp")
        holds = white is not None and black is not None and white >= DREAM_CP and black <= -DREAM_CP
        if armed:
            if holds:
                out.append(_item("dream", move["ply"], move["ply"], move["side"],
                                 {"white_cp": white, "black_cp": black}))
                armed = False
                broken = 0
        elif holds:
            broken = 0
        else:
            broken += 1
            if broken >= DREAM_REARM_PLIES:
                armed = True
    return out


def budget_crises(moves, budgets):
    out = []
    seen = set()
    for move in moves:
        side = move["side"]
        if side in seen:
            continue
        base = ((budgets or {}).get("white" if side == "w" else "black") or {}).get("base")
        remaining = move.get("remaining")
        if not base or remaining is None:
            continue
        if remaining * 1000 < base * BUDGET_CRISIS_PERMILLE:
            seen.add(side)
            out.append(_item("budget_crisis", move["ply"], move["ply"], side, {
                "remaining": int(remaining), "base": int(base), "pct": int(remaining * 100 // base),
            }))
    return out


def plan_items(moves):
    """plan_change events and the plan_pick / plan_overruled progress lines."""
    out = []
    previous = {}
    picked = set()
    for move in moves:
        extras = move.get("extras") or {}
        if "plan" not in extras:
            continue
        side = move["side"]
        plan = str(extras.get("plan"))
        target = str(extras.get("plantarget", "-"))
        old = previous.get(side)
        if plan != "none" and side not in picked:
            picked.add(side)
            out.append(_item("plan_pick", move["ply"], move["ply"], side, {"plan": plan, "target": target}))
        elif str(extras.get("planchange")) == "1" and old not in (None, "none") and plan != old and plan != "none":
            out.append(_item("plan_change", move["ply"], move["ply"], side,
                             {"plan": plan, "old_plan": old, "target": target}))
        if str(extras.get("plancheck")) == "overruled":
            out.append(_item("plan_overruled", move["ply"], move["ply"], side, {"plan": plan}))
        previous[side] = plan
    return out


def book_ends(moves):
    out = []
    had_book = set()
    done = set()
    for move in moves:
        side = move["side"]
        if side in done:
            continue
        if move.get("book"):
            had_book.add(side)
        elif side in had_book:
            done.add(side)
            out.append(_item("book_end", move["ply"], move["ply"], side, {}))
        else:
            done.add(side)
    return out


def _awakened(player):
    return int(player.get("stage") or 0) >= 1


def start_items(ctx):
    out = [_item("game_start", 0, 0, None, {})]
    if _awakened(ctx.white) and _awakened(ctx.black):
        out.append(_item("rival_meet", 0, 0, None, {
            "white": ctx.white["key"], "black": ctx.black["key"],
            "white_stage": int(ctx.white["stage"]), "black_stage": int(ctx.black["stage"]),
            "white_state": ctx.white.get("state"), "black_state": ctx.black.get("state"),
        }))
    return out


def end_items(record, ctx):
    """Items known from the result (after_end)."""
    plies = int(record.get("plies") or len(record.get("moves") or []))
    result = record.get("result")
    out = [_item("result", plies, plies, None, {}, after_end=True)]
    if result not in ("1-0", "0-1"):
        return out
    winner_side = "w" if result == "1-0" else "b"
    winner = ctx.player(winner_side)
    loser = ctx.player("b" if winner_side == "w" else "w")
    elo_w, elo_b = ctx.elo
    elo_winner, elo_loser = (elo_w, elo_b) if winner_side == "w" else (elo_b, elo_w)
    pair = {
        "winner": winner["key"], "loser": loser["key"],
        "winner_stage": int(winner.get("stage") or 0), "loser_stage": int(loser.get("stage") or 0),
        "winner_state": winner.get("state"), "loser_state": loser.get("state"),
    }
    if elo_loser - elo_winner >= UPSET_GAP:
        out.append(_item("upset", plies, plies, winner_side, {
            "elo_winner": round(elo_winner), "elo_loser": round(elo_loser), "gap": round(elo_loser - elo_winner),
        }, after_end=True))
    if not _awakened(winner) and _awakened(loser):
        out.append(_item("giant_kill", plies, plies, winner_side, dict(pair), after_end=True))
    since_w, since_l = winner.get("awakened_since"), loser.get("awakened_since")
    if (
        _awakened(winner)
        and since_w is not None
        and since_l is not None
        and since_l < since_w
        and loser.get("state") in ("declining", "normal")
        and (ctx.first_win is None or ctx.first_win(winner["key"], loser["key"]))
    ):
        out.append(_item("succession", plies, plies, winner_side, dict(pair), after_end=True))
    return out


def detect(record, ctx, finished=True):
    """Every item of a game (events and progress lines), in the order they
    become known. `finished`: the record is the whole game (False for a
    record cut short: nothing after the end)."""
    moves = record.get("moves") or []
    items = start_items(ctx)
    items += runner_events(record)
    items += brilliancies(record)
    items += dreams(moves)
    items += budget_crises(moves, ctx.budgets)
    items += plan_items(moves)
    items += book_ends(moves)
    if finished:
        items += end_items(record, ctx)
    items.sort(key=order_key)
    return items


def order_key(item):
    return (1 if item["after_end"] else 0, item["at_ply"], item["ply"], KIND_ORDER.get(item["kind"], 99))


def derived_events(items):
    """The items stored in `derived_events` (the eight derived kinds)."""
    return [item for item in items if item["kind"] in DERIVED_KINDS]
