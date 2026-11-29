"""Elo mathematics for the measurement tools.

* expected scores and the Elo equivalent of a score;
* the Elo difference of a match with a 95% interval whose variance is taken
  over colour-swapped opening pairs (the two games of a pair are correlated,
  so the pair, not the game, is the unit of observation);
* a maximum-likelihood rating of one player against anchors of known rating
  (Stockfish ladder);
* a maximum-likelihood rating fit for several players (Bradley-Terry with a
  draw counted as half a win), with standard errors.

Floating point is fine here: nothing in this module influences a game.
"""

import math

Z95 = 1.959963984540054
ELO_C = math.log(10.0) / 400.0
# Score bounds used when a perfect score must be turned into a number.
MAX_ELO = 1200.0


def expected_score(diff):
    """Expected score of a player rated `diff` Elo above the opponent."""
    return 1.0 / (1.0 + 10.0 ** (-diff / 400.0))


def elo_from_score(score):
    """Elo difference that gives the expected score `score` (0 < score < 1).
    Scores of 0 and 1 give -inf and +inf."""
    if score <= 0.0:
        return -math.inf
    if score >= 1.0:
        return math.inf
    return -400.0 * math.log10(1.0 / score - 1.0)


def clamp_elo(value, limit=MAX_ELO):
    return max(-limit, min(limit, value))


def score_of_result(result, white):
    """Score of White (`white=True`) or Black for a result string."""
    if result == "1/2-1/2":
        return 0.5
    if result == "1-0":
        return 1.0 if white else 0.0
    if result == "0-1":
        return 0.0 if white else 1.0
    raise ValueError(f"unknown result {result!r}")


def match_stats(pairs):
    """Statistics of a match from the first player's point of view.

    `pairs` is a list of clusters, each the list of that player's game
    scores (0, 0.5, 1) on one opening: normally two games, one with each
    colour. The mean is the plain score per game; its variance is the
    cluster-robust (pair-level) variance

        Var = m / (m - 1) * sum_i (S_i - n_i * mean)^2 / N^2

    with S_i the points and n_i the games of cluster i, m clusters and N
    games. With complete pairs this is the sample variance of the pair
    means divided by the number of pairs.
    """
    clusters = [list(scores) for scores in pairs if scores]
    games = sum(len(c) for c in clusters)
    stats = {
        "games": games,
        "pairs": len(clusters),
        "wins": 0,
        "draws": 0,
        "losses": 0,
        "points": 0.0,
        "score": None,
        "se": None,
        "score_lo": None,
        "score_hi": None,
        "elo": None,
        "elo_lo": None,
        "elo_hi": None,
        "draw_rate": None,
    }
    if games == 0:
        return stats
    for cluster in clusters:
        for s in cluster:
            if s == 1.0:
                stats["wins"] += 1
            elif s == 0.0:
                stats["losses"] += 1
            else:
                stats["draws"] += 1
    points = sum(sum(c) for c in clusters)
    mean = points / games
    stats["points"] = points
    stats["score"] = mean
    stats["draw_rate"] = stats["draws"] / games
    m = len(clusters)
    if m >= 2:
        spread = sum((sum(c) - len(c) * mean) ** 2 for c in clusters)
        variance = (m / (m - 1)) * spread / (games * games)
        se = math.sqrt(variance)
    else:
        se = None
    stats["se"] = se
    stats["elo"] = elo_from_score(mean)
    if se is not None:
        lo = mean - Z95 * se
        hi = mean + Z95 * se
        stats["score_lo"] = lo
        stats["score_hi"] = hi
        stats["elo_lo"] = elo_from_score(lo)
        stats["elo_hi"] = elo_from_score(hi)
    return stats


def elo_se(stats):
    """Approximate standard error of the Elo estimate of `match_stats`
    (delta method); None when it is not defined."""
    score = stats.get("score")
    se = stats.get("se")
    if score is None or se is None or not 0.0 < score < 1.0:
        return None
    return se / (ELO_C * score * (1.0 - score))


def format_elo(stats, digits=0):
    """'+35 [+5, +66]' style text for reports."""
    if stats.get("elo") is None:
        return "-"

    def fmt(value):
        if value is None:
            return "?"
        if math.isinf(value):
            return "+inf" if value > 0 else "-inf"
        # round() + 0.0 turns "-0" into "+0".
        return f"{round(value, digits) + 0.0:+.{digits}f}"

    return f"{fmt(stats['elo'])} [{fmt(stats.get('elo_lo'))}, {fmt(stats.get('elo_hi'))}]"


def wilson_interval(successes, total):
    """95% Wilson score interval of a proportion: (low, high) or (None, None)."""
    if total <= 0:
        return None, None
    p = successes / total
    z2 = Z95 * Z95
    centre = (p + z2 / (2 * total)) / (1 + z2 / total)
    half = Z95 * math.sqrt(p * (1 - p) / total + z2 / (4 * total * total)) / (1 + z2 / total)
    low = 0.0 if successes <= 0 else max(0.0, centre - half)
    high = 1.0 if successes >= total else min(1.0, centre + half)
    return low, high


def mean_interval(values):
    """Mean of a sample with its 95% interval: (mean, low, high)."""
    values = list(values)
    n = len(values)
    if n == 0:
        return None, None, None
    mean = sum(values) / n
    if n < 2:
        return mean, None, None
    variance = sum((v - mean) ** 2 for v in values) / (n - 1)
    half = Z95 * math.sqrt(variance / n)
    return mean, mean - half, mean + half


# -- rating against anchors -----------------------------------------------------


def fit_against_anchors(rows):
    """Maximum-likelihood rating of one player against rated anchors.

    `rows` is a list of dicts {"anchor": elo, "points": p, "games": n,
    "se": standard error of the mean score against this anchor or None}.
    Returns {"elo", "se", "lo", "hi", "games"}; the rating solves

        sum_k (points_k - n_k * E(R - anchor_k)) = 0.
    """
    rows = [r for r in rows if r["games"] > 0]
    total_games = sum(r["games"] for r in rows)
    if total_games == 0:
        return {"elo": None, "se": None, "lo": None, "hi": None, "games": 0}
    total_points = sum(r["points"] for r in rows)
    low = min(r["anchor"] for r in rows) - 2000.0
    high = max(r["anchor"] for r in rows) + 2000.0

    def excess(rating):
        return sum(r["points"] - r["games"] * expected_score(rating - r["anchor"]) for r in rows)

    if total_points <= 0.0:
        rating = low
    elif total_points >= total_games:
        rating = high
    else:
        for _ in range(200):
            mid = (low + high) / 2.0
            if excess(mid) > 0.0:
                low = mid
            else:
                high = mid
        rating = (low + high) / 2.0

    slope = 0.0
    noise = 0.0
    for r in rows:
        e = expected_score(rating - r["anchor"])
        slope += r["games"] * e * (1.0 - e) * ELO_C
        if r.get("se") is not None:
            noise += (r["games"] * r["se"]) ** 2
        else:
            noise += r["games"] * e * (1.0 - e)
    se = math.sqrt(noise) / slope if slope > 0.0 else None
    result = {"elo": rating, "se": se, "lo": None, "hi": None, "games": total_games}
    if se is not None:
        result["lo"] = rating - Z95 * se
        result["hi"] = rating + Z95 * se
    return result


# -- rating fit for several players ----------------------------------------------


def _solve(matrix, rhs_columns):
    """Solves matrix * X = rhs for a square matrix by Gauss-Jordan
    elimination with partial pivoting; returns X or None if singular."""
    n = len(matrix)
    width = len(rhs_columns[0]) if rhs_columns else 0
    aug = [list(matrix[i]) + list(rhs_columns[i]) for i in range(n)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(aug[r][col]))
        if abs(aug[pivot][col]) < 1e-12:
            return None
        aug[col], aug[pivot] = aug[pivot], aug[col]
        scale = aug[col][col]
        aug[col] = [v / scale for v in aug[col]]
        for row in range(n):
            if row != col and aug[row][col] != 0.0:
                factor = aug[row][col]
                aug[row] = [a - factor * b for a, b in zip(aug[row], aug[col])]
    return [row[n : n + width] for row in aug]


def fit_ratings(results, anchor=None, anchor_rating=0.0, prior_games=0.0, tolerance=1e-7):
    """Maximum-likelihood ratings of several players.

    `results` is a list of (player_a, player_b, wins_a, draws, wins_b).
    A draw counts as half a win for each side. `prior_games` adds that many
    virtual drawn games to every pair that played, which keeps ratings
    finite when a pair's score is 0% or 100%.

    Returns {"ratings": {player: elo}, "se": {player: standard error
    relative to the anchor or None}, "cov": covariance or None,
    "players": [...]}. Ratings are shifted so that `anchor` has
    `anchor_rating`; without an anchor their mean is 0.
    """
    games = {}
    points = {}
    draws = {}
    players = []
    for a, b, wins_a, drawn, wins_b in results:
        n = wins_a + drawn + wins_b
        if n <= 0 or a == b:
            continue
        for p in (a, b):
            if p not in points:
                points[p] = 0.0
                players.append(p)
        key = (a, b) if a <= b else (b, a)
        games[key] = games.get(key, 0.0) + n + prior_games
        draws[key] = draws.get(key, 0.0) + drawn + prior_games
        points[a] += wins_a + 0.5 * drawn + 0.5 * prior_games
        points[b] += wins_b + 0.5 * drawn + 0.5 * prior_games
    players.sort(key=str)
    if not players:
        return {"ratings": {}, "se": {}, "cov": None, "players": []}

    neighbours = {p: [] for p in players}
    for (a, b), n in games.items():
        neighbours[a].append((b, n))
        neighbours[b].append((a, n))

    gamma = {p: 1.0 for p in players}
    floor = 1e-12
    for _ in range(20000):
        change = 0.0
        new = {}
        for p in players:
            denom = sum(n / (gamma[p] + gamma[q]) for q, n in neighbours[p])
            value = points[p] / denom if denom > 0.0 else gamma[p]
            new[p] = max(value, floor)
        # Normalise the geometric mean to 1 to keep the numbers in range.
        log_mean = sum(math.log(v) for v in new.values()) / len(new)
        for p in players:
            new[p] = math.exp(math.log(new[p]) - log_mean)
            change = max(change, abs(math.log(new[p]) - math.log(gamma[p])))
        gamma = new
        if change < tolerance * ELO_C:
            break

    ratings = {p: math.log(gamma[p]) / ELO_C for p in players}
    if anchor is not None and anchor in ratings:
        shift = anchor_rating - ratings[anchor]
    else:
        shift = -sum(ratings.values()) / len(ratings)
    ratings = {p: clamp_elo(r + shift, 4000.0) for p, r in ratings.items()}

    # Standard errors relative to the reference player (sandwich estimate:
    # the score variance of a game is p(1-p) minus a quarter of the draw rate).
    reference = anchor if anchor is not None and anchor in ratings else players[0]
    free = [p for p in players if p != reference]
    index = {p: i for i, p in enumerate(free)}
    size = len(free)
    se = {reference: 0.0}
    cov = None
    if size:
        info = [[0.0] * size for _ in range(size)]
        meat = [[0.0] * size for _ in range(size)]
        for (a, b), n in games.items():
            e = expected_score(ratings[a] - ratings[b])
            binom = n * e * (1.0 - e)
            actual = max(binom - draws[(a, b)] / 4.0, 0.05 * binom)
            for matrix, weight in ((info, binom), (meat, actual)):
                w = weight * ELO_C * ELO_C
                if a in index:
                    matrix[index[a]][index[a]] += w
                if b in index:
                    matrix[index[b]][index[b]] += w
                if a in index and b in index:
                    matrix[index[a]][index[b]] -= w
                    matrix[index[b]][index[a]] -= w
        identity = [[1.0 if i == j else 0.0 for j in range(size)] for i in range(size)]
        inverse = _solve(info, identity)
        if inverse is not None:
            half = [
                [sum(inverse[i][k] * meat[k][j] for k in range(size)) for j in range(size)]
                for i in range(size)
            ]
            cov = [
                [sum(half[i][k] * inverse[k][j] for k in range(size)) for j in range(size)]
                for i in range(size)
            ]
            for p in free:
                variance = cov[index[p]][index[p]]
                se[p] = math.sqrt(variance) if variance > 0.0 else None
        else:
            for p in free:
                se[p] = None
    return {"ratings": ratings, "se": se, "cov": cov, "players": players, "reference": reference, "free": free}


def contrast_se(fit, weights):
    """Standard error of sum(weights[p] * rating[p]) from a `fit_ratings`
    result (None without a covariance). With weights that sum to 0 the
    value does not depend on which player is the reference, e.g. a player
    against the mean of all players (weights 1 - 1/n and -1/n)."""
    cov = fit.get("cov")
    if cov is None:
        return None
    index = {p: i for i, p in enumerate(fit["free"])}
    items = [(index[p], w) for p, w in weights.items() if p in index and w]
    variance = sum(wi * wj * cov[i][j] for i, wi in items for j, wj in items)
    return math.sqrt(variance) if variance > 0.0 else None


def against_mean_interval(fit, members, z=1.959963984540054):
    """95% interval of the mean rating of `members` (relative to the mean
    of all players, the scale of `fit_ratings` without an anchor):
    (value, low, high), low and high None without a covariance."""
    players = fit["players"]
    members = [m for m in members if m in fit["ratings"]]
    if not members:
        return None, None, None
    weights = {p: -1.0 / len(players) for p in players}
    for m in members:
        weights[m] += 1.0 / len(members)
    value = sum(fit["ratings"][m] for m in members) / len(members)
    se = contrast_se(fit, weights)
    if se is None:
        return value, None, None
    return value, value - z * se, value + z * se


def rating_difference(fit, a, b):
    """Rating of `a` minus `b` with its standard error from a `fit_ratings`
    result: (difference, se or None)."""
    diff = fit["ratings"][a] - fit["ratings"][b]
    cov = fit.get("cov")
    if cov is None:
        return diff, None
    index = {p: i for i, p in enumerate(fit["free"])}

    def c(x, y):
        if x not in index or y not in index:
            return 0.0
        return cov[index[x]][index[y]]

    variance = c(a, a) + c(b, b) - 2.0 * c(a, b)
    return diff, (math.sqrt(variance) if variance > 0.0 else None)
