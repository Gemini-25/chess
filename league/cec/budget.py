"""Node budgets (interface contract items 3, 4 and 7). Integers only.

    game base  = 30 x B x exchange_rate[family] x calc_mult
                 x talent_budget_mult x tournament_mult
    increment  = 0.5 x B x the same factors
                 (flaw budget_binge: the increment is NOT multiplied by the
                 talent multiplier)
    referee    = max(8 x B, 4 x the largest per-move average budget of the
                 two players, exchange rate excluded)

Every factor is an integer permille and each budget is one product followed
by one floor division, so the result is the same on every machine.
"""

from . import profiles

ARMAGEDDON_FULL = 1000


def scale(value, *permilles):
    """value x product(permilles) / 1000**n, rounded down."""
    for factor in permilles:
        value *= factor
    return value // (1000 ** len(permilles))


def player_budget(
    profile,
    config,
    base_budget=None,
    tournament=None,
    extra_permille=1000,
    talent_permille=None,
    armageddon_permille=ARMAGEDDON_FULL,
):
    """Budget of a node-clock player as a dict.

    Keys: base, inc (nodes), average (per-move average over a game of
    `average_moves` own moves, exchange rate excluded), factors (permille).
    """
    b = int(base_budget if base_budget is not None else config.base_budget)
    family = profiles.family_of(profile)
    stage = profiles.talent_stage(profile)
    calc_level = profiles.effective_calc(profile)
    factors = {
        "exchange": config.exchange_permille(family),
        "calc": config.calc_permille(calc_level),
        "talent": int(talent_permille)
        if talent_permille is not None
        else config.talent_permille(family, stage),
        "tournament": config.tournament_permille(tournament),
        "extra": int(extra_permille),
        "armageddon": int(armageddon_permille),
    }
    binge = profiles.has_budget_binge(profile)
    inc_talent = 1000 if binge else factors["talent"]
    common = (factors["calc"], factors["tournament"], factors["extra"], factors["armageddon"])

    base = scale(config.base_moves * b, factors["exchange"], factors["talent"], *common)
    inc = scale(b, config.increment_permille, factors["exchange"], inc_talent, *common)
    base_noex = scale(config.base_moves * b, factors["talent"], *common)
    inc_noex = scale(b, config.increment_permille, inc_talent, *common)
    moves = config.average_moves
    return {
        "base": max(1, base),
        "inc": max(0, inc),
        "average": (base_noex + moves * inc_noex) // moves,
        "calc_level": calc_level,
        "stage": stage,
        "budget_binge": binge,
        "factors": factors,
    }


def referee_budget(config, base_budget, player_averages):
    """Referee nodes per position for one game."""
    b = int(base_budget if base_budget is not None else config.base_budget)
    floor = int(config.referee.get("base_factor", 8)) * b
    largest = max([0] + [int(v) for v in player_averages])
    return max(1, floor, int(config.referee.get("player_factor", 4)) * largest)


def recheck_budget(config, referee_nodes):
    return int(config.referee.get("recheck_factor", 8)) * int(referee_nodes)


def allowance_divisor_x40(habit_hundredths):
    """40 x k, where k = 30 + 7.5 x budget_habit (habit -2 => 15, +2 => 45)."""
    habit = max(-200, min(200, int(habit_hundredths)))
    return 1200 + 3 * habit


def move_allowance(remaining, increment, habit_hundredths=0):
    """Per-move allowance of the engine: min(remaining, remaining / k + inc).

    Mirrors contract item 4 for bookkeeping checks; the engine is the one
    that applies it.
    """
    if remaining <= 0:
        return 0
    share = remaining * 40 // allowance_divisor_x40(habit_hundredths)
    return min(remaining, share + max(0, increment))
