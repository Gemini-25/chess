"""Resignation and draw adjudication (spec "경기 운영").

Pure logic over score sequences, so it can be tested without engines. All
scores are centipawns from White's point of view; `own` holds each player's
latest own score (None until that player has reported one).

Resignation: the referee sees one side at least `resign_referee_cp` ahead and
the other side's own score agrees that it is at least `resign_own_cp` behind,
for `resign_plies` consecutive plies. A player that does not agree is never
adjudicated lost.

Draw: on plies after `draw_after_ply`, the referee within `draw_referee_cp`
and both players within `draw_own_cp`, for `draw_plies` consecutive plies.

When a streak is complete the game does not end yet: the runner re-searches
the position with the re-check budget and calls `resolve`. A failed re-check
resets the streak.

`needs_referee` is the player-side half of the conditions. In "on_demand"
mode the referee is only asked on plies where it is true; on every other ply
the conditions fail whatever the referee thinks, so the outcome is the same
as with a referee call on every move.
"""

WHITE = "w"
BLACK = "b"


def other(side):
    return BLACK if side == WHITE else WHITE


class AdjudicationSettings:
    FIELDS = (
        "resign_referee_cp",
        "resign_own_cp",
        "resign_plies",
        "draw_after_ply",
        "draw_referee_cp",
        "draw_own_cp",
        "draw_plies",
        "max_plies",
    )
    DEFAULTS = {
        "resign_referee_cp": 500,
        "resign_own_cp": 300,
        "resign_plies": 10,
        "draw_after_ply": 80,
        "draw_referee_cp": 10,
        "draw_own_cp": 100,
        "draw_plies": 16,
        "max_plies": 500,
    }

    def __init__(self, values=None):
        merged = dict(self.DEFAULTS)
        for key, value in (values or {}).items():
            if key in merged:
                merged[key] = int(value)
        for key in self.FIELDS:
            setattr(self, key, merged[key])
        # Either adjudication can be switched off with a count of 0.
        self.resign_enabled = self.resign_plies > 0
        self.draw_enabled = self.draw_plies > 0

    def as_dict(self):
        return {key: getattr(self, key) for key in self.FIELDS}


class Candidate:
    """A completed streak waiting for the re-check."""

    __slots__ = ("kind", "winner", "ply")

    def __init__(self, kind, winner, ply):
        self.kind = kind  # "resign" or "draw"
        self.winner = winner  # WHITE, BLACK or None
        self.ply = ply

    def __repr__(self):
        return f"Candidate({self.kind}, winner={self.winner}, ply={self.ply})"


class Adjudicator:
    def __init__(self, settings):
        self.settings = settings
        self.resign_streak = {WHITE: 0, BLACK: 0}  # keyed by the WINNER
        self.draw_streak = 0

    # -- player-side conditions ---------------------------------------------

    def _loser_agrees(self, winner, own):
        """The side that would lose sees itself far enough behind."""
        loser_score = own.get(other(winner))
        if loser_score is None:
            return False
        if winner == WHITE:
            return loser_score >= self.settings.resign_own_cp
        return loser_score <= -self.settings.resign_own_cp

    def _players_see_draw(self, ply, own):
        if ply <= self.settings.draw_after_ply:
            return False
        limit = self.settings.draw_own_cp
        for side in (WHITE, BLACK):
            score = own.get(side)
            if score is None or abs(score) > limit:
                return False
        return True

    def needs_referee(self, ply, own):
        """True when the referee score could matter on this ply."""
        s = self.settings
        if s.resign_enabled and (self._loser_agrees(WHITE, own) or self._loser_agrees(BLACK, own)):
            return True
        return s.draw_enabled and self._players_see_draw(ply, own)

    # -- streaks -------------------------------------------------------------

    def update(self, ply, referee_cp, own):
        """Feeds one ply. `referee_cp` is None when the referee was not
        asked. Returns a Candidate when a streak is complete, else None."""
        s = self.settings
        candidate = None

        for winner in (WHITE, BLACK):
            holds = False
            if s.resign_enabled and referee_cp is not None and self._loser_agrees(winner, own):
                if winner == WHITE:
                    holds = referee_cp >= s.resign_referee_cp
                else:
                    holds = referee_cp <= -s.resign_referee_cp
            self.resign_streak[winner] = self.resign_streak[winner] + 1 if holds else 0
            if holds and self.resign_streak[winner] >= s.resign_plies:
                candidate = Candidate("resign", winner, ply)

        draw_holds = (
            s.draw_enabled
            and referee_cp is not None
            and abs(referee_cp) <= s.draw_referee_cp
            and self._players_see_draw(ply, own)
        )
        self.draw_streak = self.draw_streak + 1 if draw_holds else 0
        if candidate is None and draw_holds and self.draw_streak >= s.draw_plies:
            candidate = Candidate("draw", None, ply)
        return candidate

    def recheck_confirms(self, candidate, recheck_cp):
        """Does the re-check score (White's view) confirm the candidate?"""
        s = self.settings
        if recheck_cp is None:
            return False
        if candidate.kind == "resign":
            if candidate.winner == WHITE:
                return recheck_cp >= s.resign_referee_cp
            return recheck_cp <= -s.resign_referee_cp
        return abs(recheck_cp) <= s.draw_referee_cp

    def resolve(self, candidate, recheck_cp):
        """Applies the re-check: True ends the game, False resets the
        streak so that it has to build up again."""
        if self.recheck_confirms(candidate, recheck_cp):
            return True
        if candidate.kind == "resign":
            self.resign_streak[candidate.winner] = 0
        else:
            self.draw_streak = 0
        return False
