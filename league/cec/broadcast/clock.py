"""Timing of the broadcast (docs/m5-spectator.md 6.3, 6.4): pure functions
of the stored game and the screen settings, never of the game's future.

pause(t) is the time waited before move t is revealed:

    book move (book = 1) or a lone legal move (stop = budget):   min (1.0 s)
    otherwise  base + per_change x min(3, c) + per_line x min(4, L),
               clamped to min .. max (1.0 .. 3.0 s)
        L: intermediate lines of move t (its info lines but the last)
        c: how often the first move of the pv changed between those lines
    plus 0.5 s (still at most max) when a commentary line appeared with
    move t - 1 (reading time)

While the pause runs the intermediate lines are revealed: line i at
0.9 x pause x (nodes of line i / nodes of the move). The last line (whose
first move is the move itself) only goes out with the move.
"""

COMMENT_BONUS_MS = 500


def intermediate_lines(move):
    """The info lines of a move that may be shown before it: all but the
    last (the last decided the move)."""
    lines = move.get("lines") or []
    return list(lines[:-1])


def first_move(line):
    pv = (line.get("pv") or "").split()
    return pv[0] if pv else None


def first_move_changes(lines):
    changes = 0
    previous = None
    for index, line in enumerate(lines):
        move = first_move(line)
        if index > 0 and move != previous:
            changes += 1
        previous = move
    return changes


def is_forced(move):
    """Book moves and lone legal moves: already settled facts of the position."""
    if move.get("book"):
        return True
    extras = move.get("extras") or {}
    return extras.get("stop") == "budget"


def pause_ms(move, settings, comment_before=False):
    """Virtual milliseconds to wait before `move` is revealed."""
    low, high = settings.pause_min_ms, settings.pause_max_ms
    if is_forced(move):
        value = low
    else:
        shown = intermediate_lines(move)
        value = (
            settings.pause_base_ms
            + settings.pause_per_change_ms * min(3, first_move_changes(shown))
            + settings.pause_per_line_ms * min(4, len(shown))
        )
        value = max(low, min(high, value))
    if comment_before:
        value = min(high, value + COMMENT_BONUS_MS)
    return int(value)


def think_schedule(move, pause):
    """Virtual ms (from the start of the pause) at which each intermediate
    line of `move` is revealed. Nothing for a move without nodes (book)."""
    total = move.get("nodes") or 0
    shown = intermediate_lines(move)
    if total <= 0 or not shown or move.get("book"):
        return []
    out = []
    for line in shown:
        nodes = max(0, min(total, line.get("nodes") or 0))
        out.append(int(0.9 * pause * nodes / total))
    # Never out of order (node counts only grow, but be safe).
    for index in range(1, len(out)):
        out[index] = max(out[index], out[index - 1])
    return out


class PhaseLengths:
    """Phase lengths in virtual milliseconds, from the screen settings."""

    def __init__(self, settings):
        self.round_intro = settings.phase_ms("round_intro")
        self.round_outro = settings.phase_ms("round_outro")
        self.skip_outro = settings.phase_ms("skip_outro")
        self.pregame = settings.phase_ms("pregame")
        self.postgame = settings.phase_ms("postgame")
