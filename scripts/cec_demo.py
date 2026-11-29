"""Demo: a few games between the test profiles, shown in a browser and as PGN.

Started by scripts/demo.sh or scripts/demo.ps1:

    scripts/demo.sh                          # 12 games at B = 2,000 into data/demo/
    scripts/demo.sh --games 24 --jobs 3
    scripts/demo.sh --base-budget 30000      # league budget: about 20 CPU seconds a game
    scripts/demo.sh --out /some/folder --no-open

The games go into <out>/demo.sqlite under a run named after the settings, so
running the script again continues (finished games are skipped) and other
settings get a run of their own. Nothing stored is ever deleted. Next to the
database the script writes, rebuilt from it every time, the PGN of the run and
a replay page (<run>.html, see scripts/cec_viewer.py) that it opens in the
default browser.
"""

import argparse
import json
import os
import sys

import cec_common as c
import cec_viewer

TAG = "demo"

# (white, black) of the first game of each pair; the second game swaps colours.
PAIRINGS = [
    ("standard", "attacker"),
    ("all15", "all5"),
    ("materialist", "standard"),
    ("perfect", "awakened2"),
    ("attacker", "materialist"),
    ("perfect", "all15"),
]


def load_openings(config):
    path = config.openings_path
    try:
        with open(path, "r", encoding="utf-8") as handle:
            openings = json.load(handle)["openings"]
    except (OSError, ValueError, KeyError):
        c.say(TAG, f"no opening set at {path}: every game starts from the initial position")
        return [{"id": "startpos", "fen": "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"}]
    return openings


def build_jobs(games, openings, referee):
    jobs = []
    for index in range(games):
        pair = index // 2
        white, black = PAIRINGS[pair % len(PAIRINGS)]
        if index % 2:
            white, black = black, white
        opening = openings[pair % len(openings)]
        jobs.append(
            {
                "job_id": f"demo/{index + 1:04d}-{white}-{black}",
                "white": os.path.join(c.PROFILES_DIR, f"{white}.json"),
                "black": os.path.join(c.PROFILES_DIR, f"{black}.json"),
                "opening": {"fen": opening["fen"], "id": opening.get("id")},
                "referee_mode": referee,
            }
        )
    return jobs


def run_name(args, openings, engine):
    profiles = {}
    for pair in PAIRINGS:
        for name in pair:
            with open(os.path.join(c.PROFILES_DIR, f"{name}.json"), "r", encoding="utf-8") as handle:
                profiles[name] = json.load(handle)
    digest = c.text_digest(
        {
            "b": args.base_budget,
            "referee": args.referee,
            "seed": args.seed,
            "profiles": profiles,
            "openings": [o["fen"] for o in openings],
            "engine": c.file_sha256(engine),
        }
    )
    return f"demo-b{args.base_budget}-{digest[:8]}"


def summary(db_path, run):
    db = cec_viewer.open_readonly(db_path)
    run_row = db.execute("SELECT id FROM runs WHERE name = ?", (run,)).fetchone()
    if run_row is None:
        return
    rows = db.execute(
        "SELECT job_id, white_name, black_name, result, termination, plies, id FROM games "
        "WHERE run_id = ? ORDER BY job_id",
        (run_row[0],),
    ).fetchall()
    events = dict(
        db.execute(
            "SELECT e.kind, COUNT(*) FROM events e JOIN games g ON g.id = e.game_id "
            "WHERE g.run_id = ? AND e.confirmed = 1 GROUP BY e.kind",
            (run_row[0],),
        ).fetchall()
    )
    points = {}
    print()
    print(f"Games of run {run} ({len(rows)}):")
    print(f"  {'white':<12} {'black':<12} {'result':<8} {'plies':>5}  termination")
    for _, white, black, result, termination, plies, _ in rows:
        print(f"  {white:<12} {black:<12} {result:<8} {plies:>5}  {termination}")
        w, b = {"1-0": (1.0, 0.0), "0-1": (0.0, 1.0)}.get(result, (0.5, 0.5))
        for name, score in ((white, w), (black, b)):
            got, played = points.get(name, (0.0, 0))
            points[name] = (got + score, played + 1)
    print("Points:")
    for name, (got, played) in sorted(points.items(), key=lambda item: (-item[1][0] / item[1][1], item[0])):
        print(f"  {name:<12} {got:4.1f} / {played}")
    if events:
        print("Confirmed events: " + ", ".join(f"{kind} {count}" for kind, count in sorted(events.items())))
    db.close()


def main():
    parser = argparse.ArgumentParser(prog="scripts/demo", description=__doc__.splitlines()[0])
    parser.add_argument("--games", type=int, default=12, help="number of games (default 12: six pairings, both colours)")
    parser.add_argument("--base-budget", type=int, default=2000, help="B, nodes per move (default 2000; league: 30000)")
    parser.add_argument("--jobs", type=int, default=None, help="concurrent games (default: logical CPU cores - 1)")
    parser.add_argument("--out", default=os.path.join(c.REPO_ROOT, "data", "demo"), help="output folder (default data/demo)")
    parser.add_argument("--seed", type=int, default=2026, help="run seed (default 2026)")
    parser.add_argument("--referee", default="every_move", choices=("every_move", "on_demand", "off"))
    parser.add_argument("--no-open", action="store_true", help="do not open the replay page in a browser")
    args = parser.parse_args()
    if args.games < 1:
        raise c.ScriptError("--games must be at least 1")
    if args.jobs is not None and args.jobs < 1:
        raise c.ScriptError("--jobs must be at least 1")
    if args.base_budget < 100:
        raise c.ScriptError("--base-budget must be at least 100")

    c.adopt_cargo_target(TAG)
    engine = c.require_engine(TAG)
    config = c.load_config()
    openings = load_openings(config)
    out = c.output_dir(os.path.abspath(args.out), "--out")
    c.ensure_ignored_dir(out)
    run = run_name(args, openings, engine)
    jobs = build_jobs(args.games, openings, args.referee)
    jobs_path = os.path.join(out, f"jobs-{run}.json")
    with open(jobs_path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(jobs, handle, indent=1)
        handle.write("\n")
    db_path = os.path.join(out, "demo.sqlite")
    pgn_path = os.path.join(out, f"{run}.pgn")
    jobs_count = args.jobs or c.cpu_jobs()
    c.say(TAG, f"{args.games} games at B = {args.base_budget}, referee {args.referee}, {jobs_count} at a time")
    c.say(TAG, f"database {db_path}, run {run}")

    batch = [
        sys.executable, "-m", "cec", "batch", jobs_path,
        "--db", db_path, "--run", run, "--jobs", str(jobs_count),
        "--base-budget", str(args.base_budget), "--seed", str(args.seed),
    ]
    code = c.run(TAG, batch, cwd=c.LEAGUE_DIR, check=False)
    if code != 0:
        raise c.ScriptError(f"the batch failed (exit {code}); the games that finished are kept in {db_path}")
    c.run(TAG, [sys.executable, "-m", "cec", "pgn", "--db", db_path, "--run", run, "--out", pgn_path],
          cwd=c.LEAGUE_DIR)
    html_path, shown, _ = cec_viewer.build(db_path, os.path.join(out, f"{run}.html"), run=run)
    c.say(TAG, f"replay page with {shown} games: {html_path}")
    summary(db_path, run)
    print()
    print("Next steps:")
    print(f"  Replay page: {html_path}")
    print("  - opens in any browser, no network needed (arrow keys step through a game).")
    print(f"  PGN file: {pgn_path}")
    print("  - open it in any chess program (File > Open / Load PGN), or")
    print("  - paste its text into an online analysis board that imports PGN.")
    print("  Each PGN move carries a comment {own score/depth nodes ref referee score}.")
    print(f"  More games: run the demo again with --games {args.games * 2} (finished games are kept).")
    if not args.no_open:
        cec_viewer.open_page(html_path, TAG)
    return 0


if __name__ == "__main__":
    sys.exit(c.main_wrapper(TAG, main))
