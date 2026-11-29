"""Game statistics of the personality check (spec "성향 검증").

Per personality axis the spec names one statistic and the direction the +2
player must differ from the -2 player in:

    aggression    sacrifices per game (every-move referee)        more
    materialism   share of own moves played while behind           lower
    structure     pawns left when each side has made 30 moves      more
    trade         trades per game                                  more
    contempt      draw rate                                        lower
    budget_habit  share of the budget used by each side's move 40  lower

The spec gives the statistics in one line each; the exact readings used
here are:

* sacrifice: a confirmed `sacrifice` event of the measured player (the
  event detector of the runner, which needs the every-move referee).
* behind: after the player's own move its material (P=1, N=B=3, R=5, Q=9)
  is lower than the opponent's. The position after the move is used, so
  that the first half of an exchange the player started, or the recapture
  of an exchange the opponent started, is not counted as playing behind.
* pawns: all pawns on the board (both colours) after game ply 60, counted
  from the chess start position (the opening moves included). Games that
  ended earlier have no value.
* trade: a capture of a knight, bishop, rook or queen that the other side
  answers at once by capturing on the same square the piece that took, of
  the same value (knight and bishop count as equal). Trades of either side
  are counted: both players take part in every trade.
* budget share: nodes the player spent on its own moves up to game ply 80
  divided by the budget it received up to then (base budget plus one
  increment per own move). Games that ended earlier have no value.
* draw: the game ended drawn (by the rules or by adjudication).

The tests are one-sided: Welch's t for the means (normal approximation,
which is what the spec's 400 games per player allow) and a two-proportion
z test for the draw rate. Everything uses `math.erf`; nothing here affects
a game.
"""

import math

from .events import PIECE_PAWNS, material_counts, material_value

AXES = ("aggression", "materialism", "structure", "trade", "contempt", "budget_habit")

# axis -> (statistic, +1 when the +2 player must be higher, -1 when lower)
AXIS_STATISTIC = {
    "aggression": ("sacrifices", 1),
    "materialism": ("behind_share", -1),
    "structure": ("pawns_at_60", 1),
    "trade": ("trades", 1),
    "contempt": ("draw", -1),
    "budget_habit": ("budget_share_80", -1),
}
AXIS_KO = {
    "aggression": "공격성",
    "materialism": "물질 집착",
    "structure": "구조 선호",
    "trade": "교환 성향",
    "contempt": "무승부 회피",
    "budget_habit": "예산 습관",
}
STATISTIC_KO = {
    "sacrifices": "판당 희생 횟수 (매 수 심판)",
    "behind_share": "기물 합이 뒤진 채 둔 수의 비율",
    "pawns_at_60": "백·흑 각 30번 둔 시점의 남은 폰 수",
    "trades": "판당 교환 횟수",
    "draw": "무승부율",
    "budget_share_80": "백·흑 각 40번 둘 때까지 쓴 예산 비율",
}
# The axes whose statistic needs the referee on every move.
EVERY_MOVE_AXES = ("aggression",)
PAWN_PLY = 60
BUDGET_PLY = 80

FILES = "abcdefgh"


# -- positions ---------------------------------------------------------------------


def board_of(fen):
    """{square: piece letter} of a FEN ("e4": "P", ...)."""
    board = {}
    rows = fen.split()[0].split("/")
    for index, row in enumerate(rows):
        rank = 8 - index
        file = 0
        for ch in row:
            if ch.isdigit():
                file += int(ch)
            else:
                board[f"{FILES[file]}{rank}"] = ch
                file += 1
    return board


def capture_of(fen_before, move):
    """(moving piece, captured piece or None) of a UCI move in a position.
    En passant captures a pawn; castling captures nothing."""
    board = board_of(fen_before)
    source, target = move[:2], move[2:4]
    piece = board.get(source)
    captured = board.get(target)
    if piece is not None and piece.lower() == "p" and captured is None and source[0] != target[0]:
        captured = "p" if piece.isupper() else "P"
    return piece, captured


def material_balance(fen, side):
    """Material of `side` ("w"/"b") minus the opponent's, in pawns."""
    white, black = material_counts(fen)
    diff = material_value(white) - material_value(black)
    return diff if side == "w" else -diff


def pawn_count(fen):
    white, black = material_counts(fen)
    return white[0] + black[0]


def positions_before(start_fen, moves):
    """FEN before each stored move: the start position, then the FEN
    stored with the previous move."""
    out = []
    fen = start_fen
    for move in moves:
        out.append(fen)
        fen = move["fen"]
    return out


# -- per-game statistics -------------------------------------------------------------


def trades_in(start_fen, moves):
    """Number of trades (see the module text) in a sequence of moves."""
    before = positions_before(start_fen, moves)
    count = 0
    for index in range(len(moves) - 1):
        first, reply = moves[index], moves[index + 1]
        mover, captured = capture_of(before[index], first["move"])
        if captured is None or captured.lower() in ("p", "k") or mover is None:
            continue
        target = first["move"][2:4]
        if reply["move"][2:4] != target:
            continue
        _, taken_back = capture_of(before[index + 1], reply["move"])
        if taken_back is None:
            continue
        if PIECE_PAWNS.get(captured.lower()) == PIECE_PAWNS.get(taken_back.lower()):
            count += 1
    return count


def game_statistics(game, moves, events, side, budgets=None):
    """The six statistics of one game for the player on `side`.

    `game` is a stored game row (opening_fen, opening_plies, result,
    start_fen), `moves` its stored move rows, `events` its event rows and
    `budgets` the parsed budgets_json. Values that the game cannot give
    (too short) are None.
    """
    start = game.get("start_fen") or game["opening_fen"]
    offset = int(game.get("opening_plies") or 0)
    own = [m for m in moves if m["side"] == side]
    stats = {
        "sacrifices": sum(1 for e in events if e["kind"] == "sacrifice" and e["confirmed"] and e["side"] == side),
        "behind_share": (sum(1 for m in own if material_balance(m["fen"], side) < 0) / len(own)) if own else None,
        "pawns_at_60": None,
        "trades": trades_in(start, moves),
        "draw": 1 if game["result"] == "1/2-1/2" else 0,
        "budget_share_80": None,
    }
    for move in moves:
        if offset + move["ply"] == PAWN_PLY:
            stats["pawns_at_60"] = pawn_count(move["fen"])
            break
    reached = any(offset + m["ply"] >= BUDGET_PLY for m in moves)
    if reached and budgets is not None:
        info = budgets.get("white" if side == "w" else "black") or {}
        if info.get("clock") == "node_clock" and info.get("base"):
            counted = [m for m in own if offset + m["ply"] <= BUDGET_PLY]
            received = int(info["base"]) + int(info.get("inc") or 0) * len(counted)
            used = sum(int(m["nodes"] or 0) for m in counted)
            stats["budget_share_80"] = used / received if received else None
    return stats


# -- tests ---------------------------------------------------------------------------


def normal_upper_tail(z):
    """P(Z > z) for a standard normal Z."""
    if z == math.inf:
        return 0.0
    if z == -math.inf:
        return 1.0
    return 0.5 * math.erfc(z / math.sqrt(2.0))


def mean_and_var(values):
    n = len(values)
    if n == 0:
        return None, None
    mean = sum(values) / n
    var = sum((v - mean) ** 2 for v in values) / (n - 1) if n > 1 else None
    return mean, var


def welch_one_sided(high, low):
    """Welch's t for H1: mean(high) > mean(low), with the p value of the
    normal approximation. Returns (difference, t, p); (None, None, None)
    with fewer than two values on a side."""
    m1, v1 = mean_and_var(high)
    m2, v2 = mean_and_var(low)
    if v1 is None or v2 is None:
        return None, None, None
    diff = m1 - m2
    se = math.sqrt(v1 / len(high) + v2 / len(low))
    if se == 0.0:
        t = 0.0 if diff == 0 else math.copysign(math.inf, diff)
    else:
        t = diff / se
    return diff, t, normal_upper_tail(t)


def two_proportion_one_sided(hits_high, n_high, hits_low, n_low):
    """z test for H1: p(high) > p(low) with the pooled proportion.
    Returns (difference, z, p); (None, None, None) without games."""
    if n_high <= 0 or n_low <= 0:
        return None, None, None
    p1 = hits_high / n_high
    p2 = hits_low / n_low
    pooled = (hits_high + hits_low) / (n_high + n_low)
    se = math.sqrt(pooled * (1.0 - pooled) * (1.0 / n_high + 1.0 / n_low))
    diff = p1 - p2
    if se == 0.0:
        z = 0.0 if diff == 0 else math.copysign(math.inf, diff)
    else:
        z = diff / se
    return diff, z, normal_upper_tail(z)


def pair_means(values, keys):
    """Mean value of every colour-swapped pair (the unit of the tests): the
    two games of a pair share the opening, so they are not independent
    (measured intra-pair correlation of the budget share: +0.46). Values
    that are None are dropped; a pair with one value left keeps it. In the
    order of the keys."""
    groups = {}
    for value, key in zip(values, keys):
        if value is not None:
            groups.setdefault(key, []).append(value)
    return [sum(v) / len(v) for _, v in sorted(groups.items(), key=lambda item: str(item[0]))]


def welch_interval(high, low, z=1.959963984540054):
    """Difference of the means and its normal 95% interval (Welch's
    standard error); (None, None, None) with fewer than two values on a
    side."""
    m1, v1 = mean_and_var(high)
    m2, v2 = mean_and_var(low)
    if v1 is None or v2 is None:
        return None, None, None
    diff = m1 - m2
    se = math.sqrt(v1 / len(high) + v2 / len(low))
    return diff, diff - z * se, diff + z * se


def axis_test(axis, plus_values, minus_values, plus_keys=None, minus_keys=None):
    """The one-sided test of an axis in its expected direction.

    `plus_values` and `minus_values` are the per-game values of the
    statistic of the axis for the +2 and the -2 player (None values are
    dropped). With `plus_keys` and `minus_keys` (the colour-swapped pair of
    every game, e.g. (match, pair)) the unit of the test is the pair: Welch
    t on the pair means, for the draw rate too. Without keys the games are
    taken as independent (Welch t, two-proportion z for the draw rate).
    Returns {"statistic", "direction", "plus", "minus", "n_plus",
    "n_minus", "units", "diff", "ci", "z", "p"}: `plus` and `minus` are
    per-game means, `diff` is plus - minus in the units of the test, `ci`
    its 95% interval and `p` the p value of the expected direction.
    """
    statistic, direction = AXIS_STATISTIC[axis]
    plus = [v for v in plus_values if v is not None]
    minus = [v for v in minus_values if v is not None]
    paired = plus_keys is not None and minus_keys is not None
    result = {
        "statistic": statistic,
        "direction": direction,
        "plus": sum(plus) / len(plus) if plus else None,
        "minus": sum(minus) / len(minus) if minus else None,
        "n_plus": len(plus),
        "n_minus": len(minus),
        "units": "pairs" if paired else "games",
        "diff": None,
        "ci": (None, None),
        "z": None,
        "p": None,
    }
    if paired:
        plus_units = pair_means(plus_values, plus_keys)
        minus_units = pair_means(minus_values, minus_keys)
        result["n_plus_units"], result["n_minus_units"] = len(plus_units), len(minus_units)
        diff, low, high = welch_interval(plus_units, minus_units)
        result["ci"] = (low, high)
        if direction > 0:
            diff, z, p = welch_one_sided(plus_units, minus_units)
        else:
            diff, z, p = welch_one_sided(minus_units, plus_units)
            diff = None if diff is None else -diff
            z = None if z is None else -z
        result.update(diff=diff, z=z, p=p)
        return result
    _, low, high = welch_interval(plus, minus)
    result["ci"] = (low, high)
    if statistic == "draw":
        if direction > 0:
            diff, z, p = two_proportion_one_sided(sum(plus), len(plus), sum(minus), len(minus))
        else:
            diff, z, p = two_proportion_one_sided(sum(minus), len(minus), sum(plus), len(plus))
            diff = None if diff is None else -diff
            z = None if z is None else -z
    else:
        if direction > 0:
            diff, z, p = welch_one_sided(plus, minus)
        else:
            diff, z, p = welch_one_sided(minus, plus)
            diff = None if diff is None else -diff
            z = None if z is None else -z
    result.update(diff=diff, z=z, p=p)
    return result
