"""Commentary events from referee scores (spec "규칙 기반 자동 해설").

Detection and storage only; commentary text comes in a later milestone.
Everything here is pure logic over referee scores and FENs, fed one ply at a
time, so it works both live and on stored games, and can be tested on
hand-built sequences.

Positions are indexed by ply: position 0 is the position the detector
starts from, position t the one after move t. Scores are centipawns from
White's point of view (mate scores mapped as in `uci.score_to_cp`).

blunder    The move is `blunder_loss_cp` or more worse than the referee's
           best in the position before it: value(t-1) - value(t) from the
           mover's view. Not counted when the position before was already
           decided (|value| >= `blunder_decided_cp`).
sacrifice  Between two quiet points (no material change in the last two
           plies; a checkmate is a quiet point at once, because the game is
           over) the material balance of one side dropped by
           `sacrifice_material` pawns or more, while the referee score from
           that side's view at the later quiet point is not lower than
           before the sacrificing move (minus `sacrifice_tolerance_cp`).
           Material that the opponent gained by promoting is not counted
           as given up. A loss that the referee had already priced in is
           not a sacrifice either: before the sacrificing move the side's
           score may be at most `sacrifice_priced_in_permille` of the lost
           material below its material balance (a piece that was trapped
           for several moves and finally falls keeps the score unchanged,
           but nobody sacrificed anything).
reversal   One side was at least `reversal_advantage_cp` ahead, then the
           other side is at least that far ahead for `reversal_hold_plies`
           consecutive plies.

Blunders and sacrifices are candidates until the re-check: the positions
before and after the move are searched again with the re-check budget and
the same test is applied to those two values. A candidate that fails the
re-check is stored with confirmed = False (the raw material of the later
"brilliant move" event).

accuracy loss  max(0, value before - value after) from the mover's view,
           both values clamped to +-`accuracy_clamp_cp`.
"""

WHITE = "w"
BLACK = "b"

# Referee value of a checkmate that is on the board (`uci.MATE_CP`).
MATE_CP = 32000

PIECE_ORDER = "pnbrq"
PIECE_PAWNS = {"p": 1, "n": 3, "b": 3, "r": 5, "q": 9}

BLUNDER = "blunder"
SACRIFICE = "sacrifice"
REVERSAL = "reversal"
EVENT_KINDS = (BLUNDER, SACRIFICE, REVERSAL)


def sign_of(side):
    return 1 if side == WHITE else -1


def material_counts(fen):
    """Piece counts of a FEN: ((P, N, B, R, Q) of White, same of Black)."""
    placement = fen.split()[0] if fen else ""
    white = [0] * 5
    black = [0] * 5
    for ch in placement:
        lower = ch.lower()
        idx = PIECE_ORDER.find(lower)
        if idx < 0:
            continue
        if ch.isupper():
            white[idx] += 1
        else:
            black[idx] += 1
    return tuple(white), tuple(black)


def material_value(counts):
    """Value of one side's piece counts in pawns (P=1, N=B=3, R=5, Q=9)."""
    return sum(PIECE_PAWNS[PIECE_ORDER[i]] * n for i, n in enumerate(counts))


def promotion_gain(before, after):
    """Pawns of material the mover gained by promoting (0 if it did not).

    `before` and `after` are the mover's own piece counts around its move.
    """
    if after[0] != before[0] - 1:
        return 0
    for i in range(1, 5):
        if after[i] == before[i] + 1:
            return PIECE_PAWNS[PIECE_ORDER[i]] - 1
    return 0


def clamp(value, limit):
    return max(-limit, min(limit, value))


def accuracy_loss(before_cp, after_cp, side, clamp_cp=1000):
    """Loss of one move in centipawns (>= 0), or None without both values."""
    if before_cp is None or after_cp is None:
        return None
    sign = sign_of(side)
    return max(0, sign * clamp(before_cp, clamp_cp) - sign * clamp(after_cp, clamp_cp))


class EventSettings:
    DEFAULTS = {
        "blunder_loss_cp": 200,
        "blunder_decided_cp": 500,
        "sacrifice_material": 2,
        "sacrifice_tolerance_cp": 20,
        "sacrifice_priced_in_permille": 500,
        "reversal_advantage_cp": 100,
        "reversal_hold_plies": 6,
        "accuracy_clamp_cp": 1000,
    }

    def __init__(self, values=None):
        merged = dict(self.DEFAULTS)
        for key, value in (values or {}).items():
            if key in merged:
                merged[key] = int(value)
        for key, value in merged.items():
            setattr(self, key, value)

    def as_dict(self):
        return {key: getattr(self, key) for key in self.DEFAULTS}


def make_event(ply, kind, side, confirmed, data):
    return {"ply": ply, "kind": kind, "side": side, "confirmed": bool(confirmed), "data": data}


class EventDetector:
    """Incremental detector; call `on_move` once per ply, in order.

    `recheck(ply)` must return (before_cp, after_cp), the re-check scores of
    the positions before and after move `ply` from White's view, or None when
    no re-check is possible. `start_ply` is the number of moves played
    before position 0 (plies in events are counted from the game start).
    """

    def __init__(self, settings, start_ref_cp, start_fen, recheck=None, start_ply=0):
        self.settings = settings
        self.recheck = recheck
        self.start_ply = start_ply
        self.ref = [start_ref_cp]
        self.counts = [material_counts(start_fen)]
        self.changed = [False]
        self.side = [None]
        # Promotion gain in pawns of the mover of each ply.
        self.promo = [0]
        self.last_quiet = 0
        # Reversal state.
        self.holder = None
        self.holder_peak = 0
        self.challenge = None
        self._recheck_cache = {}

    # -- helpers -------------------------------------------------------------

    def _game_ply(self, t):
        return self.start_ply + t

    def _recheck(self, t):
        if self.recheck is None:
            return None
        if t not in self._recheck_cache:
            self._recheck_cache[t] = self.recheck(self._game_ply(t))
        return self._recheck_cache[t]

    def _balance(self, t, side):
        white, black = self.counts[t]
        diff = material_value(white) - material_value(black)
        return diff if side == WHITE else -diff

    # -- feeding -------------------------------------------------------------

    def on_move(self, side, ref_cp, fen):
        """Feeds the move just played by `side`; `ref_cp` is the referee
        score of the new position (None if unknown), `fen` its FEN.
        Returns the events that became known with this ply."""
        t = len(self.ref)
        prev_counts = self.counts[t - 1]
        counts = material_counts(fen)
        self.ref.append(ref_cp)
        self.counts.append(counts)
        self.changed.append(counts != prev_counts)
        self.side.append(side)
        mover_idx = 0 if side == WHITE else 1
        self.promo.append(promotion_gain(prev_counts[mover_idx], counts[mover_idx]))

        events = []
        blunder = self._check_blunder(t)
        if blunder:
            events.append(blunder)
        events.extend(self._check_sacrifice(t))
        reversal = self._check_reversal(t)
        if reversal:
            events.append(reversal)
        return events

    # -- blunder -------------------------------------------------------------

    def _is_blunder(self, before_cp, after_cp, side):
        s = self.settings
        sign = sign_of(side)
        before = sign * before_cp
        after = sign * after_cp
        return (before - after) >= s.blunder_loss_cp and abs(before) < s.blunder_decided_cp

    def _check_blunder(self, t):
        before_cp = self.ref[t - 1]
        after_cp = self.ref[t]
        side = self.side[t]
        if before_cp is None or after_cp is None:
            return None
        if not self._is_blunder(before_cp, after_cp, side):
            return None
        sign = sign_of(side)
        data = {
            "before_cp": before_cp,
            "after_cp": after_cp,
            "loss_cp": sign * (before_cp - after_cp),
            "rechecked": False,
        }
        confirmed = False
        checked = self._recheck(t)
        if checked is not None and checked[0] is not None and checked[1] is not None:
            data["rechecked"] = True
            data["recheck_before_cp"] = checked[0]
            data["recheck_after_cp"] = checked[1]
            data["recheck_loss_cp"] = sign * (checked[0] - checked[1])
            confirmed = self._is_blunder(checked[0], checked[1], side)
        return make_event(self._game_ply(t), BLUNDER, side, confirmed, data)

    # -- sacrifice -----------------------------------------------------------

    def _is_quiet(self, t):
        if self._is_mate(t):
            # Checkmate ends every exchange: nothing can be taken back.
            return True
        if self.changed[t]:
            return False
        return t < 2 or not self.changed[t - 1]

    def _is_mate(self, t):
        """Position `t` is a checkmate (the referee value of a finished game
        is exactly +-MATE_CP, see `game.terminal_value`)."""
        ref = self.ref[t]
        return ref is not None and abs(ref) == MATE_CP

    def _not_priced_in(self, before_cp, move_ply, side, drop):
        """The score before the sacrificing move must not already be far
        below the side's material balance (see the module documentation)."""
        sign = sign_of(side)
        balance_cp = 100 * self._balance(move_ply - 1, side)
        allowed = self.settings.sacrifice_priced_in_permille * drop // 10
        return sign * before_cp - balance_cp >= -allowed

    def _check_sacrifice(self, t):
        if not self._is_quiet(t):
            return []
        q1 = self.last_quiet
        self.last_quiet = t
        first_change = None
        for p in range(q1 + 1, t + 1):
            if self.changed[p]:
                first_change = p
                break
        if first_change is None:
            return []
        s = self.settings
        events = []
        for side in (WHITE, BLACK):
            opponent_promotions = sum(
                self.promo[p] for p in range(q1 + 1, t + 1) if self.side[p] != side
            )
            drop = self._balance(q1, side) - self._balance(t, side) - opponent_promotions
            if drop < s.sacrifice_material:
                continue
            # The sacrificing move: the first capture of the sequence when
            # this side made it, otherwise this side's move just before it.
            move_ply = first_change if self.side[first_change] == side else first_change - 1
            if move_ply < 1 or self.side[move_ply] != side:
                continue
            base_cp = self.ref[move_ply - 1]
            end_cp = self.ref[t]
            if base_cp is None or end_cp is None:
                continue
            sign = sign_of(side)
            if sign * end_cp < sign * base_cp - s.sacrifice_tolerance_cp:
                continue
            if not self._not_priced_in(base_cp, move_ply, side, drop):
                continue
            data = {
                "material_drop": drop,
                "quiet_before_ply": self._game_ply(q1),
                "quiet_after_ply": self._game_ply(t),
                "before_cp": base_cp,
                "after_cp": end_cp,
                "rechecked": False,
            }
            confirmed = False
            checked = self._recheck(move_ply)
            if checked is not None and checked[0] is not None and checked[1] is not None:
                data["rechecked"] = True
                data["recheck_before_cp"] = checked[0]
                data["recheck_after_cp"] = checked[1]
                confirmed = sign * checked[1] >= sign * checked[0] - s.sacrifice_tolerance_cp and (
                    self._not_priced_in(checked[0], move_ply, side, drop)
                )
            events.append(make_event(self._game_ply(move_ply), SACRIFICE, side, confirmed, data))
        return events

    # -- reversal ------------------------------------------------------------

    def _check_reversal(self, t):
        ref_cp = self.ref[t]
        s = self.settings
        if ref_cp is None:
            # An unknown score neither keeps nor breaks the lead, but it
            # does interrupt a challenge that must hold on consecutive plies.
            self.challenge = None
            return None
        if ref_cp >= s.reversal_advantage_cp:
            ahead = WHITE
        elif ref_cp <= -s.reversal_advantage_cp:
            ahead = BLACK
        else:
            ahead = None

        if self.holder is None:
            if ahead is not None:
                self.holder = ahead
                self.holder_peak = abs(ref_cp)
            return None
        if ahead == self.holder:
            self.holder_peak = max(self.holder_peak, abs(ref_cp))
            self.challenge = None
            return None
        if ahead is None:
            self.challenge = None
            return None

        if self.challenge is None:
            self.challenge = {"start": t, "count": 0, "peak": 0}
        self.challenge["count"] += 1
        self.challenge["peak"] = max(self.challenge["peak"], abs(ref_cp))
        if self.challenge["count"] < s.reversal_hold_plies:
            return None
        data = {
            "from_side": self.holder,
            "lost_lead_cp": self.holder_peak,
            "new_lead_cp": self.challenge["peak"],
            "swing_cp": self.holder_peak + self.challenge["peak"],
            "confirmed_ply": self._game_ply(t),
        }
        event = make_event(self._game_ply(self.challenge["start"]), REVERSAL, ahead, True, data)
        self.holder = ahead
        self.holder_peak = self.challenge["peak"]
        self.challenge = None
        return event


def detect_events(settings, start_ref_cp, start_fen, plies, recheck=None, start_ply=0):
    """Runs the detector over a whole game.

    `plies` is a list of (side, referee_cp, fen) for moves 1..n.
    """
    detector = EventDetector(settings, start_ref_cp, start_fen, recheck, start_ply)
    events = []
    for side, ref_cp, fen in plies:
        events.extend(detector.on_move(side, ref_cp, fen))
    return events


def count_events(events, confirmed_only=True):
    """{kind: count} over a list of event dicts."""
    counts = {kind: 0 for kind in EVENT_KINDS}
    for event in events:
        if confirmed_only and not event.get("confirmed"):
            continue
        if event["kind"] in counts:
            counts[event["kind"]] += 1
    return counts
