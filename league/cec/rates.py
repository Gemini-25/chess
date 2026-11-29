"""Exchange-rate mathematics (tools/m3_rates.py, docs/m3-families.md 12.4).

A family's budget-Elo curve is measured at a few budget multipliers m. The
ratings come from one maximum-likelihood fit of all games with the standard
alpha-beta player at 1x as 0. Between neighbouring points the curve is a
straight line in log2(m); the proposed exchange rate is the m at which the
curve reaches 0 (the strength of the standard alpha-beta player).

The interval of the rate comes from a parametric bootstrap: every match's
win/draw/loss counts are drawn again from a multinomial with the observed
shares, all ratings are fitted again and the crossing is found again. The
2.5% and 97.5% points of the replicates give the 95% interval; a replicate
whose curve does not reach 0 inside the measured range counts as beyond
that end.

Floating point is fine here: nothing in this module influences a game.
"""

import math
import random

from . import elo


def log2(value):
    return math.log(value, 2)


def interpolate(points, x):
    """Value of a piecewise linear curve at `x`, extended linearly beyond
    its ends. `points` is a list of (x, y) sorted by x. Returns (value,
    extrapolated)."""
    if not points:
        return None, False
    if len(points) == 1:
        return points[0][1], x != points[0][0]
    if x <= points[0][0]:
        (x0, y0), (x1, y1) = points[0], points[1]
        extrapolated = x < points[0][0]
    elif x >= points[-1][0]:
        (x0, y0), (x1, y1) = points[-2], points[-1]
        extrapolated = x > points[-1][0]
    else:
        extrapolated = False
        for (x0, y0), (x1, y1) in zip(points, points[1:]):
            if x0 <= x <= x1:
                break
    if x1 == x0:
        return y0, extrapolated
    return y0 + (x - x0) * (y1 - y0) / (x1 - x0), extrapolated


def crossing(points, target=0.0):
    """Where a piecewise linear curve first reaches `target`, scanning from
    the lowest x. Returns (x, side, segment): `side` is "inside" with the x
    of the crossing and the index of its segment, "below" when the whole
    curve is above the target (the crossing lies left of the measured
    range), "above" when it is below the target everywhere (right of the
    range), (None, "none", None) without points."""
    if not points:
        return None, "none", None
    for index, (x, y) in enumerate(points):
        if y == target:
            return x, "inside", max(0, index - 1)
    for index, ((x0, y0), (x1, y1)) in enumerate(zip(points, points[1:])):
        if (y0 - target) * (y1 - target) < 0:
            return x0 + (target - y0) * (x1 - x0) / (y1 - y0), "inside", index
    if all(y > target for _, y in points):
        return None, "below", None
    return None, "above", None


def monotone(points):
    """True when the curve never falls from one point to the next."""
    return all(y1 >= y0 for (_, y0), (_, y1) in zip(points, points[1:]))


# -- a fast rating fit for the bootstrap ---------------------------------------------


def fit_newton(results, anchor, prior_games=0.5, iterations=50, tolerance=1e-9):
    """Maximum-likelihood ratings of a connected set of players (draw =
    half a win, `prior_games` virtual draws per pair), as `elo.fit_ratings`
    computes them, by Newton steps. Returns {player: elo} with `anchor` at
    0; a player not connected to the anchor is left out."""
    games = {}
    points = {}
    for a, b, wins_a, drawn, wins_b in results:
        n = wins_a + drawn + wins_b
        if n <= 0 or a == b:
            continue
        key = (a, b) if a <= b else (b, a)
        entry = games.setdefault(key, [0.0, 0.0])
        entry[0] += n + prior_games
        score_a = wins_a + 0.5 * drawn + 0.5 * prior_games
        entry[1] += score_a if key[0] == a else (n + prior_games - score_a)
        points[a] = points.get(a, 0.0)
        points[b] = points.get(b, 0.0)
    # Players reachable from the anchor.
    neighbours = {}
    for a, b in games:
        neighbours.setdefault(a, []).append(b)
        neighbours.setdefault(b, []).append(a)
    if anchor not in neighbours:
        return {anchor: 0.0}
    seen = {anchor}
    stack = [anchor]
    while stack:
        p = stack.pop()
        for q in neighbours[p]:
            if q not in seen:
                seen.add(q)
                stack.append(q)
    free = sorted(p for p in seen if p != anchor)
    index = {p: i for i, p in enumerate(free)}
    rating = {p: 0.0 for p in seen}
    c = elo.ELO_C
    for _ in range(iterations):
        size = len(free)
        grad = [0.0] * size
        hess = [[0.0] * size for _ in range(size)]
        for (a, b), (n, s_a) in games.items():
            if a not in seen:
                continue
            e = 1.0 / (1.0 + math.exp(-c * (rating[a] - rating[b])))
            g = c * (s_a - n * e)
            h = c * c * n * e * (1.0 - e)
            if a in index:
                grad[index[a]] += g
                hess[index[a]][index[a]] += h
            if b in index:
                grad[index[b]] -= g
                hess[index[b]][index[b]] += h
            if a in index and b in index:
                hess[index[a]][index[b]] -= h
                hess[index[b]][index[a]] -= h
        step = elo._solve(hess, [[v] for v in grad]) if size else []
        if step is None:
            break
        largest = 0.0
        for p in free:
            delta = step[index[p]][0]
            # Damped steps keep the iteration stable for lopsided scores.
            delta = max(-400.0, min(400.0, delta))
            rating[p] += delta
            largest = max(largest, abs(delta))
        if largest < tolerance:
            break
    return {p: elo.clamp_elo(r, 4000.0) for p, r in rating.items()}


def resample_results(results, rng):
    """One parametric bootstrap replicate of match results: each match's
    counts are drawn from a multinomial with the observed shares."""
    out = []
    for a, b, wins, draws, losses in results:
        n = wins + draws + losses
        if n <= 0:
            out.append((a, b, 0, 0, 0))
            continue
        pw = wins / n
        pd = draws / n
        w = d = 0
        for _ in range(n):
            u = rng.random()
            if u < pw:
                w += 1
            elif u < pw + pd:
                d += 1
        out.append((a, b, w, d, n - w - d))
    return out


def percentile(values, share):
    """The `share` quantile (0..1) of a sorted list (nearest rank)."""
    if not values:
        return None
    k = min(len(values) - 1, max(0, int(math.ceil(share * len(values))) - 1))
    return values[k]


def bootstrap(results, statistic, replicates=2000, seed=2026):
    """Values of `statistic(results)` over parametric bootstrap replicates
    (fixed seed). `statistic` returns a number, +-inf for "beyond the
    range", or None (left out)."""
    rng = random.Random(seed)
    values = []
    for _ in range(replicates):
        value = statistic(resample_results(results, rng))
        if value is not None:
            values.append(value)
    values.sort()
    return values


def interval_of(values):
    """(2.5%, 97.5%) points of sorted bootstrap values."""
    if not values:
        return None, None
    return percentile(values, 0.025), percentile(values, 0.975)


def straddles(low, high, line):
    """True when [low, high] contains `line` (unknown ends straddle)."""
    if low is None or high is None:
        return True
    return low <= line <= high
