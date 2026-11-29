"""The engine families as the runner sees them (milestone 3).

Names, display names, the planner's plan vocabulary and the parsing of the
planner's plan line (docs/m3-families.md 8.2 and 8.6), the trial league
roster, and the plan statistics of the family distinctness check (8.10).

The engine prints English names only; the Korean display names live here.
"""

import json
import statistics

from . import profiles
from .config import ConfigError

# The league families in display order (config/league.toml [families]).
LEAGUE_FAMILIES = ("alphabeta", "human", "knowledge", "mcts", "planner")
# The families added in milestone 3.
NEW_FAMILIES = ("human", "knowledge", "mcts", "planner")
REFEREE_FAMILY = "alphabeta"

FAMILY_KO = {
    "alphabeta": "정통파",
    "human": "인간형",
    "knowledge": "지식형",
    "mcts": "직관파",
    "planner": "계획형",
    "baseline": "기준점",
}
FAMILY_KIND_KO = {
    "alphabeta": "알파베타",
    "human": "선택 탐색",
    "knowledge": "지식형",
    "mcts": "MCTS",
    "planner": "계획형",
    "baseline": "마일스톤 1 기준점",
}

# Plans of the planner family: (number, `plan=` name, display name).
PLANS = (
    (0, "kingside_attack", "킹사이드 공격"),
    (1, "queenside_advance", "퀸사이드 폰 전진"),
    (2, "central_break", "중앙 돌파"),
    (3, "weak_pawn", "약한 폰 공략"),
    (4, "open_file", "열린 파일 장악"),
    (5, "trade_down", "교환 후 엔드게임"),
    (6, "outpost", "전초기지 확보"),
    (7, "consolidate", "수비 정비"),
)
NO_PLAN = "none"
PLAN_NAMES = tuple(name for _, name, _ in PLANS)
PLAN_KO = {name: ko for _, name, ko in PLANS}
PLAN_KO[NO_PLAN] = "계획 없음"
# The five keys of the plan line, in order.
PLAN_KEYS = ("plan", "plantarget", "planage", "planchange", "planfit")


def family_ko(name):
    """Display name of a family ("인간형 (human)")."""
    ko = FAMILY_KO.get(name)
    return f"{ko} ({name})" if ko else str(name)


def parse_families(text, config, default=None):
    """A list of family names from a command-line value.

    "league" or "all" (and an empty value without `default`) give the
    league list of the configuration; otherwise a comma-separated list.
    Every name must have an exchange rate in the configuration, so a typo
    fails here and not after the first game.
    """
    if text is None or str(text).strip() == "":
        if default is not None:
            return list(default)
        text = "league"
    text = str(text).strip()
    if text in ("league", "all"):
        names = config.league_families
    else:
        names = [part.strip() for part in text.split(",") if part.strip()]
    known = set(config.known_families()) | set(config.league_families)
    unknown = [name for name in names if name not in known]
    if unknown:
        raise ConfigError(
            f"unknown famil{'y' if len(unknown) == 1 else 'ies'} {', '.join(unknown)}; "
            f"known: {', '.join(sorted(known))}"
        )
    if len(set(names)) != len(names):
        raise ConfigError("a family is named twice")
    if not names:
        raise ConfigError("no family given")
    return list(names)


def parse_family(text, config):
    """Exactly one family name from a command-line value (`--family`):
    "league", "all" and comma lists are refused, and the name must be
    known (see `parse_families`). Returns the name."""
    value = str(text or "").strip()
    if value in ("league", "all") or "," in value:
        raise ConfigError(f"--family takes one family name, not {value!r}")
    return parse_families(value, config)[0]


def plan_info(extras):
    """The plan line of one move, or None when the move has none.

    `extras` is the dict of `info string key=value` tokens of the move
    (`moves.extras`). Returns {"plan", "target", "age", "change", "fit"}
    with the numbers as integers (None when a value is missing or not a
    number). A plan name outside the vocabulary is kept as it is.
    """
    if not isinstance(extras, dict) or "plan" not in extras:
        return None

    def number(key):
        value = extras.get(key)
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    return {
        "plan": str(extras.get("plan")),
        "target": str(extras.get("plantarget", "-")),
        "age": number("planage"),
        "change": number("planchange"),
        "fit": number("planfit"),
    }


def trial_league_roster(families=LEAGUE_FAMILIES, levels=(5, 10, 15)):
    """The trial league: one player per family and level (all abilities at
    the level, personality 0). The level-10 player is the family's standard
    player."""
    roster = []
    for family in families:
        for level in levels:
            label = "standard" if level == 10 else f"all{level}"
            roster.append(profiles.make_profile(f"{family}-{label}", family, level))
    return roster


# -- source runs -----------------------------------------------------------------


def select_runs(store, prefix, pool=False, label=""):
    """The runs of `store` whose name starts with `prefix` ("" matches
    every run), as {run id: name}. A database can hold several runs (a
    smoke test with another B or roster lands in the same file), and
    pooling their games silently mixes conditions, so more than one
    matching run is refused unless `pool`; the error names the runs."""
    rows = store.db.execute("SELECT id, name FROM runs ORDER BY id").fetchall()
    runs = {row["id"]: row["name"] for row in rows if row["name"].startswith(prefix or "")}
    if len(runs) > 1 and not pool:
        names = ", ".join(sorted(runs.values()))
        where = f" in {label}" if label else ""
        raise ConfigError(
            f"{len(runs)} runs{where} match '{prefix}': {names}; give the exact run name "
            "(it is printed by the tool that played the games) or pool them on purpose"
        )
    return runs


# -- plan statistics -------------------------------------------------------------


def plan_sequences(store, game, family="planner"):
    """The own moves of every `family` side of a stored game, as a list of
    lists (one per such side) of {"plan", "target", "age", "change", "fit",
    "book"} dicts in move order. Moves without a plan line are given as
    plan None."""
    sides = []
    for side, key in (("w", "white"), ("b", "black")):
        profile = store.get_profile(game[f"{key}_hash"])
        if profile is None or profile.get("family") != family:
            continue
        sequence = []
        for move in store.moves(game["id"]):
            if move["side"] != side:
                continue
            extras = move.get("extras")
            if isinstance(extras, str):
                extras = json.loads(extras or "{}")
            info = plan_info(extras) or {"plan": None, "target": None, "age": None, "change": None, "fit": None}
            info["book"] = bool(move.get("book"))
            sequence.append(info)
        sides.append(sequence)
    return sides


def cluster_ratio_interval(clusters, z=1.959963984540054):
    """95% interval of sum(y) / sum(n) over clusters (y, n), e.g. the
    plan-fitting moves of each game side: the moves of one side are not
    independent, so the side is the unit (ratio estimator with the
    linearised variance). (None, None) with fewer than two clusters that
    count."""
    used = [(y, n) for y, n in clusters if n > 0]
    k = len(used)
    total = sum(n for _, n in used)
    if k < 2 or total <= 0:
        return None, None
    ratio = sum(y for y, _ in used) / total
    variance = k / (k - 1) * sum((y - ratio * n) ** 2 for y, n in used) / total ** 2
    half = z * variance ** 0.5
    return ratio - half, ratio + half


def plan_statistics(sequences):
    """Statistics of the planner's plan line over many game sides
    (docs/m3-families.md 8.10).

    `sequences` is a list of own-move lists as `plan_sequences` returns.

    * persistence: lengths of runs of consecutive own moves with the same
      plan (not "none"); a run cut off by the end of the game is counted
      apart ("censored").
    * usage: share of own moves (with a plan line) under each plan.
    * changes: plan changes (planchange=1) per game side.
    * fit: share of planfit=1 among own moves that are not book moves and
      have a plan other than "none".
    """
    completed = []
    censored = []
    none_runs = []
    usage = {}
    changes = []
    fit_moves = 0
    fit_hits = 0
    fit_by_plan = {}
    moves_with_line = 0
    moves_without_line = 0
    # Per game side (the cluster of the intervals): (fit hits, fit moves)
    # and (sum of completed run lengths, completed runs).
    side_fit = []
    side_runs = []
    for sequence in sequences:
        change_count = 0
        run_plan = None
        run_length = 0
        hits_before, moves_before, runs_before = fit_hits, fit_moves, len(completed)
        for index, move in enumerate(sequence):
            plan = move.get("plan")
            if plan is None:
                moves_without_line += 1
            else:
                moves_with_line += 1
                usage[plan] = usage.get(plan, 0) + 1
                if move.get("change") == 1:
                    change_count += 1
                if plan != NO_PLAN and not move.get("book") and move.get("fit") in (0, 1):
                    fit_moves += 1
                    fit_hits += move["fit"]
                    entry = fit_by_plan.setdefault(plan, [0, 0])
                    entry[0] += 1
                    entry[1] += move["fit"]
            if plan == run_plan and plan is not None:
                run_length += 1
            else:
                if run_plan is not None and run_length:
                    (none_runs if run_plan == NO_PLAN else completed).append(run_length)
                run_plan = plan
                run_length = 1 if plan is not None else 0
        if run_plan is not None and run_length:
            if run_plan == NO_PLAN:
                none_runs.append(run_length)
            else:
                censored.append(run_length)
        changes.append(change_count)
        side_fit.append((fit_hits - hits_before, fit_moves - moves_before))
        runs = completed[runs_before:]
        side_runs.append((sum(runs), len(runs)))

    def summary(values):
        if not values:
            return {"count": 0, "mean": None, "median": None, "max": None}
        return {
            "count": len(values),
            "mean": sum(values) / len(values),
            "median": statistics.median(values),
            "max": max(values),
        }

    buckets = (("1", 1, 1), ("2", 2, 2), ("3", 3, 3), ("4", 4, 4), ("5~8", 5, 8), ("9 이상", 9, None))
    histogram = []
    for label, low, high in buckets:
        histogram.append(
            (label, sum(1 for v in completed if v >= low and (high is None or v <= high)))
        )
    total_usage = sum(usage.values())
    return {
        "sides": len(sequences),
        "moves": moves_with_line + moves_without_line,
        "moves_with_line": moves_with_line,
        "moves_without_line": moves_without_line,
        "persistence": summary(completed),
        "censored": summary(censored),
        "none_runs": summary(none_runs),
        "histogram": histogram,
        "usage": {plan: count / total_usage for plan, count in sorted(usage.items())} if total_usage else {},
        "usage_counts": dict(sorted(usage.items())),
        "changes_per_side": (sum(changes) / len(changes)) if changes else None,
        "fit_moves": fit_moves,
        "fit_ratio": (fit_hits / fit_moves) if fit_moves else None,
        "fit_ci": cluster_ratio_interval(side_fit),
        "persistence_ci": cluster_ratio_interval(side_runs),
        "fit_by_plan": {plan: (n, hits / n if n else None) for plan, (n, hits) in sorted(fit_by_plan.items())},
    }
