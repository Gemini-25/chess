"""Family distinctness check (spec "가문 구별 검증", docs/m3-families.md 12.4).

A fixed set of positions is taken from the trial league games and every
player is asked for its move in each of them, on its own:
`ucinewgame`, `position fen <opening> moves <game moves>`, `go nodes N`.
Two players agree on a position when they choose the same move.

This module holds the engine side (`Prober`) and the pure parts: which
positions of a game are candidates, the seeded order in which they are
tried, and the agreement statistics with their 95% intervals.
"""

import math

from . import elo, profiles
from .config import ConfigError
from .game import _check_setup_notes, _configure_cec
from .seeds import DetRng, derive_seed
from .uci import EngineFailure, UciEngine, score_to_cp

# Spec: positions after 16 game moves (8 by each side), so that no player
# is still within its opening knowledge (at most 8 own moves).
MIN_HISTORY = 16
PER_GAME = 4
GAP_CP = 200
AGREE_MAX = 0.70
MARGIN = 0.10
UNSUPPORTED_SEARCHMOVES = "searchmoves"


class SearchmovesUnsupported(ConfigError):
    """The engine ignores `go searchmoves` (a milestone 2 build)."""


class Prober:
    """One engine process that answers single positions for one profile.

    Every query starts with `ucinewgame`, so an answer depends only on the
    position with its history, the profile, the seed and the node count
    (engine interface section 14: separate positions get `ucinewgame`).
    """

    def __init__(self, config, profile, base_budget, seed=0, name="probe"):
        self.config = config
        self.profile = profile
        cfg = config.engine
        self.engine = UciEngine(
            [config.engine_path],
            name=name,
            startup_timeout=float(cfg.get("startup_timeout_s", 20.0)),
            command_timeout=float(cfg.get("command_timeout_s", 20.0)),
        )
        self.engine.start()
        notes = _configure_cec(self.engine, config, profile, int(seed), int(base_budget), 0, {})
        _check_setup_notes(name, notes)

    def _timeout(self, nodes):
        cfg = self.config.engine
        return float(cfg.get("watchdog_base_s", 30.0)) + nodes / max(1, int(cfg.get("watchdog_min_nps", 20000)))

    def search(self, fen, moves, nodes, searchmoves=None):
        """The engine's answer (`SearchOutcome`) to `go nodes N`."""
        self.engine.new_game()
        self.engine.set_position(fen, list(moves))
        args = f"nodes {int(nodes)}"
        if searchmoves:
            args += " searchmoves " + " ".join(searchmoves)
        outcome = self.engine.go(args, timeout=self._timeout(nodes))
        if searchmoves:
            for note in outcome.notes:
                lowered = note.lower()
                if UNSUPPORTED_SEARCHMOVES in lowered and "not supported" in lowered:
                    raise SearchmovesUnsupported(
                        "the engine ignores `go searchmoves` (milestone 2 build); the referee's second "
                        "best move cannot be found"
                    )
            if outcome.bestmove not in searchmoves:
                raise ConfigError(f"the engine answered {outcome.bestmove} outside searchmoves")
        return outcome

    def legal(self, fen, moves):
        self.engine.set_position(fen, list(moves))
        return self.engine.legal()

    def close(self):
        try:
            self.engine.close()
        except (EngineFailure, OSError):
            pass


def outcome_cp(outcome):
    """Score of a search in centipawns from the mover's view (mate scores
    as in `uci.score_to_cp`)."""
    return score_to_cp(outcome.score_kind, outcome.score_value)


def referee_gap(prober, fen, moves, nodes, legal):
    """(best move, best cp, second cp) of the referee: one search for the
    best move, one with that move left out (`searchmoves`)."""
    first = prober.search(fen, moves, nodes)
    rest = [m for m in legal if m != first.bestmove]
    second = prober.search(fen, moves, nodes, searchmoves=rest)
    return first.bestmove, outcome_cp(first), outcome_cp(second)


def candidate_plies(total_plies, min_history=MIN_HISTORY):
    """Numbers of game moves before the candidate positions of a game with
    `total_plies` moves: every position after at least `min_history` moves
    in which the game still went on."""
    return list(range(min_history, total_plies))


def seeded_order(items, seed, *label):
    """`items` in an order drawn from (seed, label)."""
    order = list(items)
    DetRng(derive_seed(seed, "distinct", *label)).shuffle(order)
    return order


def position_id(fen, moves):
    """Stable id of a position with its history."""
    return profiles.profile_hash([fen, list(moves)])[:16]


# -- agreement statistics ---------------------------------------------------------------


def agreement(answers_a, answers_b, positions):
    """(same, compared) of two players over the positions both answered.
    `answers_*` map position id -> move."""
    same = 0
    compared = 0
    for pid in positions:
        a = answers_a.get(pid)
        b = answers_b.get(pid)
        if a is None or b is None:
            continue
        compared += 1
        same += 1 if a == b else 0
    return same, compared


def paired_difference(pairs_x, pairs_y, positions):
    """Mean of x_i - y_i with its 95% interval, where x_i and y_i are the
    agreement indicators (1 = the two players of that pair chose the same
    move) of two player pairs on position i. `pairs_x` and `pairs_y` are
    ((answers, answers), (answers, answers)). Returns (mean, low, high, n)."""
    (a1, b1), (a2, b2) = pairs_x, pairs_y
    values = []
    for pid in positions:
        moves = (a1.get(pid), b1.get(pid), a2.get(pid), b2.get(pid))
        if any(m is None for m in moves):
            continue
        x = 1 if moves[0] == moves[1] else 0
        y = 1 if moves[2] == moves[3] else 0
        values.append(x - y)
    n = len(values)
    if n == 0:
        return None, None, None, 0
    mean = sum(values) / n
    if n < 2:
        return mean, None, None, n
    var = sum((v - mean) ** 2 for v in values) / (n - 1)
    half = elo.Z95 * math.sqrt(var / n)
    return mean, mean - half, mean + half, n


def pair_verdict(cross, self_a, self_b, margin=MARGIN, limit=AGREE_MAX):
    """The spec's test for one family pair.

    `cross` is the agreement of the two families' 1x players, `self_a` and
    `self_b` the agreement of each family's 0.5x and 2x players (all as
    shares, or None). Passes when cross <= limit and cross <= min(self) -
    margin.
    """
    if cross is None or self_a is None or self_b is None:
        return None
    return cross <= limit and cross <= min(self_a, self_b) - margin
