#!/usr/bin/env python3
"""Milestone 3 test players: writes or checks profiles/m3/.

    .venv/bin/python tools/m3_profiles.py --write    (profiles/m3/<family>/*.json, profiles/m3/test-league.json)
    .venv/bin/python tools/m3_profiles.py --check    (exit 1 when a file differs from the generator)

Every new family (human, knowledge, mcts, planner) gets the eight test
players of milestone 2 (standard, all5, all15, perfect, attacker,
materialist, awakened2, awakened3). They are the alpha-beta players of
profiles/test/ with another family; `cec.profiles.test_profiles(family)`
makes them. profiles/m3/test-league.json is the roster of the trial league:
one player per league family and level 5, 10, 15 with personality 0. The
referee stays profiles/test/referee.json (alpha-beta) for every game.

--check also confirms that profiles/test/ still equals the generator for
the alpha-beta family.
"""

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "league"))

from cec import families, profiles  # noqa: E402
from cec.config import Config, ConfigError  # noqa: E402


def expected_files(config):
    """{relative path: JSON document} of everything the tool writes."""
    out = {}
    for family in families.NEW_FAMILIES:
        players = profiles.test_profiles(family)
        for name in profiles.TEST_PLAYER_NAMES:
            out[f"profiles/m3/{family}/{name}.json"] = players[name]
    roster = families.trial_league_roster(config.league_families)
    out["profiles/m3/test-league.json"] = {
        "meta": {
            "note": "trial league of milestone 3: one player per family and level, personality 0",
            "families": config.league_families,
            "levels": [5, 10, 15],
            "referee": "profiles/test/referee.json",
        },
        "players": roster,
    }
    return out


def reference_files():
    """profiles/test/ as the generator makes it for the alpha-beta family."""
    players = profiles.test_profiles(profiles.DEFAULT_FAMILY)
    return {f"profiles/test/{name}.json": profile for name, profile in players.items()}


def read_json(path):
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true", help="write profiles/m3/")
    mode.add_argument("--check", action="store_true", help="compare the files with the generator")
    parser.add_argument("--config", default=None)
    parser.add_argument("--root", default=ROOT, help="repository root to write into or check")
    args = parser.parse_args(argv)
    config = Config.load(args.config)
    wanted = expected_files(config)
    if args.write:
        for rel, document in sorted(wanted.items()):
            path = os.path.join(args.root, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            profiles.save_profile(document, path)
        print(f"wrote {len(wanted)} files under {os.path.join(args.root, 'profiles', 'm3')}")
        return 0
    problems = []
    for rel, document in sorted({**wanted, **reference_files()}.items()):
        found = read_json(os.path.join(args.root, rel))
        if found is None:
            problems.append(f"{rel}: missing or unreadable")
        elif found != document:
            problems.append(f"{rel}: differs from the generator")
    for problem in problems:
        print(problem)
    print(f"checked {len(wanted) + len(reference_files())} files: {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
