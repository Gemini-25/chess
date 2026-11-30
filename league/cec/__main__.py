"""Command line of the match runner.

    python -m cec play  --white W.json --black B.json [--opening N] [--seed S]
    python -m cec batch JOBS.json --db FILE.sqlite --run NAME [--jobs N]
    python -m cec openings --count 240 --seed 2026 [--out FILE]
    python -m cec openings --verify [--file FILE]
    python -m cec pgn --db FILE.sqlite [--run NAME] [--job JOB] [--out FILE.pgn] [--spoilers]
    python -m cec watch [--quick] [--new] [--db FILE] [--jobs N] [--no-open] ...

Run it from the league/ directory (or put league/ on PYTHONPATH).
"""

import argparse
import json
import os
import sys

from . import openings as openings_mod
from . import pgn as pgn_mod
from . import profiles
from .batch import run_batch
from .config import Config, ConfigError
from .game import GameAborted, play_game
from .measure import Progress
from .store import Store


def _load_config(args):
    config = Config.load(args.config)
    overrides = {}
    if getattr(args, "base_budget", None):
        overrides.setdefault("budget", {})["base_budget"] = int(args.base_budget)
    # --family changes the players only; the referee stays the configured
    # alpha-beta referee unless --referee-family names another family.
    if getattr(args, "referee_family", None):
        overrides.setdefault("referee", {})["family"] = args.referee_family
    return config.with_overrides(overrides) if overrides else config


def _resolve_player(value, config, family=None):
    """A player given as a profile path, a profile or a full player spec."""
    if isinstance(value, str):
        path = value if os.path.isabs(value) or os.path.exists(value) else config.resolve(value)
        value = {"profile": profiles.load_profile(path)}
    if isinstance(value, dict) and family and isinstance(value.get("profile"), dict):
        value = dict(value)
        value["profile"] = profiles.with_family(value["profile"], family)
    return value


def _fmt(value, width):
    return ("-" if value is None else str(value)).rjust(width)


def cmd_play(args):
    config = _load_config(args)
    opening = {"fen": "startpos"}
    if args.fen:
        opening = {"fen": args.fen}
    elif args.opening is not None:
        items = openings_mod.load_openings(args.openings or config.openings_path)
        if not 0 <= args.opening < len(items):
            raise ConfigError(f"opening index must be within 0..{len(items) - 1}")
        opening = {"fen": items[args.opening]["fen"], "id": items[args.opening].get("id")}
    job = {
        "job_id": args.job_id,
        "white": _resolve_player(args.white, config, args.family),
        "black": _resolve_player(args.black, config, args.family),
        "opening": opening,
        "seed": args.seed,
        "referee_mode": args.referee,
        "tournament": args.tournament,
        "armageddon": args.armageddon,
    }

    def on_move(m):
        if args.quiet:
            return
        print(
            f"{_fmt(m['ply'], 4)} {m['side']} {m['move']:<6}"
            f" own {_fmt(m['score_cp'], 7)} d{_fmt(m['depth'], 3)}"
            f" nodes {_fmt(m['nodes'], 9)} left {_fmt(m['remaining'], 10)}"
            f" ref {_fmt(m['ref_cp'], 7)} loss {_fmt(m['loss_cp'], 5)}"
            + ("  book" if m["book"] else ""),
            flush=True,
        )

    if args.db:
        # A run belongs to one configuration: find out before the game is
        # played, not after, whether this one may be stored there.
        with Store(args.db) as store:
            run_id = store.ensure_run(args.run, config, purpose="play")
            if store.game_by_job(run_id, args.job_id) is not None:
                raise ConfigError(
                    f"job {args.job_id!r} already exists in run {args.run!r}; give another --job-id or --run"
                )
    result = play_game(job, config, on_move=on_move)
    print()
    print(f"white: {result['white_name']}   black: {result['black_name']}")
    print(f"result: {result['result']}  ({result['termination']}, {result['plies']} plies)")
    budgets = result["budgets"]
    print(
        f"budgets: white {budgets['white'].get('base')}+{budgets['white'].get('inc')}, "
        f"black {budgets['black'].get('base')}+{budgets['black'].get('inc')}, "
        f"referee {budgets['referee_nodes']} per position"
    )
    print(f"engine build: {result['engine_build']['label']}   seed: {result['seed']}")
    if any(m["san"] for m in result["moves"]):
        print("moves: " + " ".join(m["san"] or m["move"] for m in result["moves"]))
    for event in result["events"]:
        mark = "" if event["confirmed"] else " (not confirmed by the re-check)"
        print(f"event: ply {event['ply']} {event['kind']} by {event['side']}{mark}")
    for error in result["errors"]:
        print(f"error: attempt {error['attempt']} ply {error['ply']} {error['side']} {error['kind']}: {error['detail']}")
    if args.db:
        with Store(args.db) as store:
            run_id = store.ensure_run(args.run, config, result["engine_build"], purpose="play")
            if store.game_by_job(run_id, result["job_id"]) is not None:
                print(f"not stored: job {result['job_id']!r} already exists in run {args.run!r}")
            else:
                store.save_game(run_id, result)
                print(f"stored in {args.db} (run {args.run!r})")
    return 0


def cmd_batch(args):
    config = _load_config(args)
    with open(args.jobs_file, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    jobs = data["jobs"] if isinstance(data, dict) else data
    if not isinstance(jobs, list):
        raise ConfigError("the job file must hold a list of jobs")
    for index, job in enumerate(jobs):
        job.setdefault("job_id", f"job/{index:06d}")
        job["white"] = _resolve_player(job.get("white"), config, args.family)
        job["black"] = _resolve_player(job.get("black"), config, args.family)
    summary = run_batch(
        jobs,
        config,
        args.db,
        args.run,
        workers=args.jobs,
        purpose="batch",
        run_seed=args.seed,
        progress=None if args.quiet else Progress(args.run),
        allow_build_change=args.allow_build_change,
    )
    print(
        f"{summary['played']} played, {summary['skipped']} skipped (already stored), "
        f"{summary['failed']} failed, {summary['wall_s']:.1f}s"
    )
    for failure in summary["failures"][:10]:
        print(f"failed: {failure['job_id']} ({failure['kind']}): {failure['detail'].splitlines()[-1]}")
    return 0 if summary["failed"] == 0 else 1


def build_parser():
    parser = argparse.ArgumentParser(prog="python -m cec", description="CEC match runner")
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p):
        p.add_argument("--config", default=None, help="path to league.toml")
        p.add_argument("--base-budget", type=int, default=None, help="B (default: configuration)")
        p.add_argument("--family", default=None, help="play every player profile as this family (not the referee)")
        p.add_argument("--referee-family", default=None, help="family of the referee (default: the referee profile's)")
        p.add_argument("--quiet", action="store_true")

    play = sub.add_parser("play", help="play one game")
    common(play)
    play.add_argument("--white", required=True, help="profile JSON of White")
    play.add_argument("--black", required=True, help="profile JSON of Black")
    play.add_argument("--opening", type=int, default=None, help="index into the opening set")
    play.add_argument("--openings", default=None, help="opening set JSON")
    play.add_argument("--fen", default=None, help="start from this FEN instead")
    play.add_argument("--seed", type=int, default=1)
    play.add_argument("--referee", default=None, choices=("every_move", "on_demand", "off"))
    play.add_argument("--tournament", default=None, help="tournament multiplier name")
    play.add_argument("--armageddon", action="store_true")
    play.add_argument("--db", default=None, help="store the game in this SQLite file")
    play.add_argument("--run", default="play", help="run name in the database")
    play.add_argument("--job-id", default="game")
    play.set_defaults(func=cmd_play)

    batch = sub.add_parser("batch", help="play a list of jobs in parallel")
    common(batch)
    batch.add_argument("jobs_file", help="JSON file: a list of jobs or {\"jobs\": [...]}")
    batch.add_argument("--db", required=True)
    batch.add_argument("--run", required=True, help="run name (resumes when it exists)")
    batch.add_argument("--jobs", type=int, default=None, help="concurrent games (default: cores - 1)")
    batch.add_argument("--seed", type=int, default=2026, help="run seed for jobs that carry no seed of their own")
    batch.add_argument("--allow-build-change", action="store_true")
    batch.set_defaults(func=cmd_batch)

    sub.add_parser("openings", help="generate or verify an opening set (see python -m cec.openings -h)", add_help=False)
    sub.add_parser("watch", help="the spectator: the exhibition league, live (python -m cec watch -h)", add_help=False)

    pgn = sub.add_parser("pgn", help="export stored games as PGN")
    pgn.add_argument("--db", required=True, help="SQLite file")
    pgn.add_argument("--run", default=None, help="only this run")
    pgn.add_argument("--job", default=None, help="only this job id")
    pgn.add_argument("--out", default=None, help="output file (default: standard output)")
    pgn.add_argument("--no-comments", action="store_true", help="moves only, without score comments")
    pgn.add_argument("--spoilers", action="store_true",
                     help="export a spectator database (holds games that were not broadcast yet)")
    pgn.set_defaults(func=pgn_mod.main)
    return parser


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "openings":
        return openings_mod.main(argv[1:])
    if argv and argv[0] == "watch":
        from .web.app import main as watch_main

        return watch_main(argv[1:])
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (ConfigError, GameAborted) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
