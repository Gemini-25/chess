"""The director: which game the live screen follows (docs/m5-spectator.md 11).

Every match that has a game on air or coming is scored on the spec's four
items, compared lexicographically (an earlier item always wins; a later one
only decides between equals):

    1. stakes     players of the match with a title / promotion /
                  relegation at stake (source.stakes on the shown table)
    2. rating     live Elo gap of the game: < 50 -> 3, < 100 -> 2, < 200 -> 1
    3. swing      largest referee change between two plies within the next
                  16 plies from the current position: >= 300 cp -> 2,
                  >= 150 -> 1 (the computed record, possibly not shown yet:
                  the spec's one exception, used only when choosing)
    4. awakened   both players awakened -> 1

then division and board. Choosing happens when a round starts and when the
followed game is done (after its post-game card). A match whose next game
follows and that is level with the best on items 1 and 2 keeps the screen.
While a game is on air the director only moves when another match's stakes
rose above the followed one's, the game was shown for 45 s or more (virtual
time) and no commentary line appeared in its last 6 plies; ratings or
swings never move it mid-game (a switch would hint at a coming swing).

The reason shown on screen only uses visible information: the swing item
reads records that are not shown yet, so it never appears in the reason (a
game picked for its swing shows its first visible item, or "다음 판").
"""

ON_AIR = ("pregame", "live", "postgame")
STAKE_TEXT = {
    "champion": "우승 경쟁",
    "promotion": "승격 경쟁",
    "relegation": "강등권 싸움",
    "qualification": "진출 경쟁",
}
SWING_CLAMP = 1000
RECENT_COMMENT_PLIES = 6
ENDING_PLIES = 4


def _current(games):
    """The game of a match that is on air or next (None when it is over)."""
    return next((g for g in games if g.position.phase != "done"), None)


class Director:
    def __init__(self, settings=None):
        cfg = dict(settings or {})
        self.rating_gaps = [int(x) for x in cfg.get("rating_gaps", (50, 100, 200))]
        self.swing_cp = sorted(int(x) for x in cfg.get("swing_cp", (150, 300)))
        self.swing_plies = int(cfg.get("swing_plies", 16))
        self.min_dwell_ms = float(cfg.get("min_dwell_s", 45)) * 1000.0
        self.focus = None
        self.match = None
        self.reason = ""
        self.since_vt = 0.0
        self.round_index = None
        self.switches = []  # (vt, from gid, to gid, why) for the tests

    # -- the four items -----------------------------------------------------------------

    def rating_tier(self, game, book):
        white, black = book.before(game.slot.job_id, game.slot.white, game.slot.black)
        gap = abs(white - black)
        tiers = len(self.rating_gaps)
        for index, limit in enumerate(self.rating_gaps):
            if gap < limit:
                return tiers - index, round(gap)
        return 0, round(gap)

    def swing_tier(self, game):
        record = game.record
        if record is None:
            return 0
        moves = record.get("moves") or []
        start = game.position.visible_ply if game.position.phase == "live" else 0
        previous = record.get("start_ref_cp") if start == 0 else moves[start - 1].get("ref_cp")
        biggest = 0
        for move in moves[start:start + self.swing_plies]:
            value = move.get("ref_cp")
            if value is not None and previous is not None:
                a = max(-SWING_CLAMP, min(SWING_CLAMP, value))
                b = max(-SWING_CLAMP, min(SWING_CLAMP, previous))
                biggest = max(biggest, abs(a - b))
            previous = value
        tier = 0
        for index, limit in enumerate(self.swing_cp):
            if biggest >= limit:
                tier = index + 1
        return tier

    @staticmethod
    def awakened_pair(game, players):
        white = players.get(game.slot.white) or {}
        black = players.get(game.slot.black) or {}
        return 1 if white.get("awakened") and black.get("awakened") else 0

    def score(self, match, game, stakes, book, players, with_swing=True):
        stake = stakes.get(match.key)
        count = stake.count if stake is not None else 0
        rating, gap = self.rating_tier(game, book)
        swing = self.swing_tier(game) if with_swing else 0
        return (count, rating, swing, self.awakened_pair(game, players)), gap

    def reason_for(self, match, score, gap, stakes, decided=None):
        """The reason shown on screen: the item that decided against the
        runner-up (`decided`), else the first visible item that is not zero.
        The swing (item 3) is never named: it comes from moves that are not
        broadcast yet, and naming it would hint at a coming swing (7.8)."""
        count, rating, _swing, awakened = score
        if decided == 1 and rating:
            return f"레이팅 {gap}점 차"
        if decided == 3 and awakened:
            return "각성 선수끼리"
        if count:
            reasons = (stakes.get(match.key).reasons if stakes.get(match.key) else ()) or ()
            return " · ".join(STAKE_TEXT.get(r, r) for r in reasons) or "걸린 것이 있는 판"
        if rating:
            return f"레이팅 {gap}점 차"
        if awakened:
            return "각성 선수끼리"
        return "다음 판"

    # -- choosing ------------------------------------------------------------------------

    def _recent_comment(self, game):
        record = game.record or {}
        visible = game.position.visible_ply
        for line in record.get("cm_lines") or []:
            if line.get("after_end"):
                continue
            at = int(line["at_ply"])
            if 1 <= at <= visible and visible - at < RECENT_COMMENT_PLIES:
                return True
        return False

    @staticmethod
    def _ending(game):
        if game.position.phase != "live" or game.record is None:
            return False
        return len(game.record.get("moves") or []) - game.position.visible_ply <= ENDING_PLIES

    def _set(self, game, match, reason, vt, why):
        previous = self.focus
        self.focus = game.slot.job_id
        self.match = match.key
        self.reason = reason
        self.since_vt = vt
        self.switches.append((vt, previous, self.focus, why))
        return self.focus, self.reason

    def choose(self, rnd, stakes, book, players, vt=0.0):
        """(gid, reason) when the followed game changes, else None."""
        if rnd is None or rnd.phase not in ("intro", "live"):
            return None
        stakes = stakes or {}
        candidates = []
        followed = None
        followed_match = None
        for match, games in rnd.matches:
            game = _current(games)
            for g in games:
                if g.slot.job_id == self.focus:
                    followed, followed_match = g, match
            if game is not None:
                candidates.append((match, game))
        if not candidates:
            return None
        # A game in its last few moves is not worth a switch (the viewer
        # would see one move and its post-game card): when choosing, and
        # only then, the record says so (the same exception as the swing).
        lasting = [(m, g) for m, g in candidates if not self._ending(g)]
        if lasting:
            candidates = lasting
        new_round = self.round_index != rnd.index
        self.round_index = rnd.index
        if followed is not None and followed.position.phase != "done" and not new_round:
            return self._maybe_switch(followed, followed_match, candidates, stakes, book, players, vt)
        scored = []
        for match, game in candidates:
            score, gap = self.score(match, game, stakes, book, players)
            scored.append((score, -match.division, -match.board, match, game, gap))
        scored.sort(key=lambda item: item[:3], reverse=True)
        best_score, _d, _b, best_match, best_game, gap = scored[0]
        if followed_match is not None and not new_round:
            for score, _d, _b, match, game, _gap in scored:
                if match.key == followed_match.key and score[:2] == best_score[:2]:
                    return self._set(game, match, f"{game.slot.game_no}국 이어서", vt, "same match")
        decided = None
        if len(scored) > 1:
            runner_up = scored[1][0]
            decided = next((i for i in range(4) if best_score[i] != runner_up[i]), None)
        return self._set(best_game, best_match, self.reason_for(best_match, best_score, gap, stakes, decided), vt,
                         "round start" if new_round else "after the game")

    def _maybe_switch(self, followed, followed_match, candidates, stakes, book, players, vt):
        if followed.position.phase != "live":
            return None
        if vt - self.since_vt < self.min_dwell_ms or self._recent_comment(followed):
            return None
        own = stakes.get(followed_match.key)
        own_count = own.count if own is not None else 0
        best = None
        for match, game in candidates:
            if match.key == followed_match.key:
                continue
            stake = stakes.get(match.key)
            count = stake.count if stake is not None else 0
            if count > own_count and (best is None or count > best[0]):
                best = (count, match, game)
        if best is None:
            return None
        _count, match, game = best
        score, gap = self.score(match, game, stakes, book, players, with_swing=False)
        return self._set(game, match, self.reason_for(match, score, gap, stakes), vt, "stakes rose")
