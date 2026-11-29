#!/usr/bin/env python3
"""Milestone 3 runner checks that need no games (independent verification).

Checks the runner-side rules of milestone 3 from the code alone:

    referee    every family's test profiles and every tool context keep the
               alpha-beta referee (--family never changes it)
    budgets    the exchange rate of every family scales the game base and
               the increment, and leaves the per-move average and the
               referee budget alone (spec "심판 엔진": rate excluded)
    ratesref   tools/m3_rates.py stands in for an exchange rate m with the
               player's budget multiplier; the referee budget of such a
               game must equal that of a league game at exchange rate m
    league     the trial league schedule: 840 games, the every-move
               referee on every game, colour-swapped pairs, openings
               distinct within a pair (and in the whole league with >= 420
               openings), distinct seeds
    sources    (--league-db) the source games of tools/m3_distinct.py come
               from one trial-league run only
    icc        (--icc-db) intra-pair correlation of the personality
               statistics (cec/stylestats.py) over colour-swapped pairs;
               the one-sided tests of tools/m3_style.py treat games as
               independent, which is only right when this is about 0

    .venv/bin/python tools/m3_runner_checks.py
    .venv/bin/python tools/m3_runner_checks.py --league-db data/m3/league.sqlite --icc-db data/m3/style.sqlite

Exit code 0 when every check passed (icc only reports).
"""

import argparse
import json
import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "league"))
sys.path.insert(0, os.path.join(ROOT, "tools"))

from cec import budget, families, profiles, stylestats  # noqa: E402
from cec.config import Config  # noqa: E402
from cec.store import Store  # noqa: E402

FAILURES = []


def check(ok, text):
    print(("ok    " if ok else "FAIL  ") + text)
    if not ok:
        FAILURES.append(text)


def section_referee(config):
    for family in families.LEAGUE_FAMILIES:
        referee = profiles.test_profiles(family)["referee"]
        check(referee.get("family") == "alphabeta" and referee.get("referee") is True,
              f"referee: test_profiles({family!r}) keeps an alpha-beta referee")
    check(not config.referee.get("family"), "referee: the configuration names no referee family override")


def section_budgets(config):
    b = config.base_budget
    ab = profiles.make_profile("ab", "alphabeta", 10)
    ab_budget = budget.player_budget(ab, config)
    for family in families.NEW_FAMILIES:
        for rate in (0.25, 0.5, 2.0, 4.0):
            cfg = config.with_overrides({"budget": {"exchange_rate": {family: rate}}})
            player = budget.player_budget(profiles.make_profile("p", family, 10), cfg)
            want_base = int(config.base_moves * b * rate)
            want_inc = int(b * 0.5 * rate)
            check(player["base"] == want_base and player["inc"] == want_inc,
                  f"budgets: {family} at rate {rate:g}: base {player['base']} (want {want_base}), inc {player['inc']} (want {want_inc})")
            check(player["average"] == ab_budget["average"],
                  f"budgets: {family} at rate {rate:g}: per-move average {player['average']} excludes the rate")
            ref = budget.referee_budget(cfg, None, [player["average"], ab_budget["average"]])
            check(ref == budget.referee_budget(config, None, [ab_budget["average"]] * 2),
                  f"budgets: {family} at rate {rate:g}: referee budget {ref} excludes the rate")


def section_ratesref(config):
    import m3_rates

    ones = {name: 1.0 for name in config.data["budget"].get("exchange_rate", {})}
    flat = config.with_overrides({"budget": {"exchange_rate": ones}})
    ab = profiles.make_profile("ab", "alphabeta", 10)
    for mult in (250, 500, 1000, 2000, 4000):
        std = profiles.make_profile("p", "human", 10)
        tool = budget.player_budget(std, flat, extra_permille=mult)
        # The referee budget m3_rates puts in its jobs.
        tool_ref = m3_rates.referee_nodes(flat, None, std, ab)
        league_cfg = config.with_overrides({"budget": {"exchange_rate": dict(ones, human=mult / 1000)}})
        league = budget.player_budget(std, league_cfg)
        league_ref = budget.referee_budget(league_cfg, None, [league["average"], budget.player_budget(ab, league_cfg)["average"]])
        check(tool["base"] == league["base"] and tool["inc"] == league["inc"],
              f"ratesref: x{mult / 1000:g} player budget {tool['base']}+{tool['inc']} equals the league's")
        check(tool_ref == league_ref,
              f"ratesref: x{mult / 1000:g} referee {tool_ref} nodes in m3_rates, {league_ref} in a league game at that rate")


def section_league(config):
    import m3_league

    roster = families.trial_league_roster(config.league_families)
    for count in (240, 420):
        openings = [{"fen": f"8/8/8/8/8/8/8/K6k w - - 0 {i + 1}", "id": i} for i in range(count)]
        jobs, mode = m3_league.schedule(roster, 4, openings, 2026)
        check(len(roster) == 15 and len(jobs) == 840, f"league ({count} openings): 15 players, {len(jobs)} games")
        check(all(job["referee_mode"] == "every_move" for job in jobs), f"league ({count} openings): every-move referee on every game")
        check(len({job["seed"] for job in jobs}) == len(jobs), f"league ({count} openings): distinct game seeds")
        by_match = {}
        for job in jobs:
            by_match.setdefault(job["meta"]["match"], []).append(job)
        within = all(len({j["opening"]["fen"] for j in items}) == 4 for items in by_match.values())
        check(within, f"league ({count} openings): four different openings per pair")
        swapped = True
        for items in by_match.values():
            for rnd in range(4):
                two = [j for j in items if j["meta"]["round"] == rnd]
                swapped = swapped and len(two) == 2 and two[0]["white"] == two[1]["black"] and two[0]["opening"] == two[1]["opening"]
        check(swapped, f"league ({count} openings): each round is one colour-swapped pair on one opening")
        if count >= 420:
            pair_openings = [(m, j["opening"]["fen"]) for m, items in by_match.items() for j in items]
            fens = {fen for _, fen in pair_openings}
            check(len(fens) == 420 and mode == "global", f"league ({count} openings): no opening used by two pairs")


def section_sources(path):
    import m3_distinct
    import m3_plans
    from cec.config import ConfigError

    for tool, load in (
        ("m3_distinct --build", lambda: {g["run"] for g in m3_distinct.load_source_games([os.path.abspath(path)], "league-")}),
        ("m3_plans", lambda: set(m3_plans.collect([os.path.abspath(path)], "planner", "league-")[3])),
    ):
        try:
            runs = sorted(load())
        except ConfigError as exc:
            check(True, f"sources: {tool} refuses to pool several runs ({exc})")
            continue
        check(len(runs) <= 1, f"sources: {tool} would read games from {len(runs)} run(s): {', '.join(runs)}")


def section_icc(path):
    values = {}
    with Store(path, readonly=True) as store:
        for game in store.games():
            meta = json.loads(game.get("meta_json") or "{}")
            if "pair" not in meta or "a" not in meta:
                continue
            stats = stylestats.game_statistics(
                game, store.moves(game["id"]), store.events(game_id=game["id"]), meta["a"], json.loads(game["budgets_json"])
            )
            key = (game["run_id"], meta.get("match"), meta["pair"])
            for name, value in stats.items():
                values.setdefault(name, {}).setdefault(key, []).append(value)
    for name, by_pair in sorted(values.items()):
        pairs = [p for p in by_pair.values() if len(p) == 2 and None not in p]
        xs = [x for p in pairs for x in p]
        if len(pairs) < 10:
            print(f"info  icc: {name}: {len(pairs)} complete pairs, too few")
            continue
        mean = sum(xs) / len(xs)
        var = sum((x - mean) ** 2 for x in xs) / (len(xs) - 1)
        if var == 0:
            print(f"info  icc: {name}: no variance")
            continue
        icc = sum((p[0] - mean) * (p[1] - mean) for p in pairs) / len(pairs) / var
        inflation = math.sqrt(1 + icc) if icc > -1 else float("nan")
        print(f"info  icc: {name}: {len(pairs)} pairs, intra-pair correlation {icc:+.3f}, "
              f"true SE / independent-game SE about {inflation:.2f}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", default=None)
    parser.add_argument("--league-db", default=None, help="trial league database (sources check)")
    parser.add_argument("--icc-db", default=None, help="database of colour-swapped pair matches (icc report)")
    args = parser.parse_args(argv)
    config = Config.load(args.config)
    section_referee(config)
    section_budgets(config)
    section_ratesref(config)
    section_league(config)
    if args.league_db:
        section_sources(args.league_db)
    if args.icc_db:
        section_icc(args.icc_db)
    print(f"{len(FAILURES)} failure(s)")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
