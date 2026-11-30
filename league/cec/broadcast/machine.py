"""The states of the broadcast and the transitions between them, as tables
(docs/m5-spectator.md 4.1, 6.1, 6.2). The room checks every change it makes
against these tables; the tests walk every cell.
"""

# Round phases. "none": before the first round.
ROUND_PHASES = ("none", "intro", "live", "outro", "finished")
ROUND_TRANSITIONS = frozenset(
    {
        ("none", "intro"),  # the first round is computed and the league started
        ("none", "finished"),  # a source without rounds
        ("intro", "live"),  # the intro is over
        ("live", "outro"),  # every match of the round is done
        ("outro", "intro"),  # the next round is computed
        ("outro", "finished"),  # there is no next round
        ("intro", "outro"),  # skipped round whose games were revealed during the intro
        ("none", "live"),  # fast mode: rounds go without intro
        ("live", "live"),  # fast mode: straight into the next round
        ("outro", "live"),  # fast mode after an outro
        ("intro", "finished"),
        ("live", "finished"),  # fast mode: the last round is done
    }
)

# Game phases. The result is visible from postgame on.
GAME_PHASES = ("scheduled", "pregame", "live", "postgame", "done")
GAME_TRANSITIONS = frozenset(
    {
        ("scheduled", "pregame"),
        ("pregame", "live"),
        ("live", "postgame"),
        ("postgame", "done"),
        # Fast mode and "다음 라운드로": revealed at once, without cards.
        ("scheduled", "done"),
        ("pregame", "done"),
        ("live", "done"),
    }
)

# Clock states shown on every screen (6.1), and the Korean text.
CLOCK_STATES = ("idle", "running", "paused", "no_viewers", "waiting", "finished")
CLOCK_TEXT = {
    "idle": "시작 전",
    "running": "방송 중",
    "paused": "멈춤",
    "no_viewers": "보는 화면 없음",
    "waiting": "준비 중",
    "finished": "끝",
}
MODES = ("watch", "fast")


class MachineError(Exception):
    """A change the tables do not allow (a bug in the room)."""


def check_round(old, new):
    if (old, new) not in ROUND_TRANSITIONS:
        raise MachineError(f"round phase {old} -> {new} is not allowed")


def check_game(old, new):
    if (old, new) not in GAME_TRANSITIONS:
        raise MachineError(f"game phase {old} -> {new} is not allowed")


def clock_state(started, finished, waiting, paused, viewers, mode):
    """The clock state from the facts, in priority order. `viewers`: some
    screen is watching (or the test run assumes one). Fast mode has no
    broadcast clock, so it never stops for want of viewers (6.6)."""
    if finished:
        return "finished"
    if not started:
        return "idle"
    if paused:
        return "paused"
    if waiting:
        return "waiting"
    if mode == "watch" and not viewers:
        return "no_viewers"
    return "running"
