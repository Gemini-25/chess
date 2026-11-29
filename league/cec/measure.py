"""Helpers shared by the measurement tools (tools/m2_*.py).

Common command-line options, colour-swapped opening pairs with deterministic
seeds, match statistics read back from the database, node bookkeeping
checks, progress output and the Korean markdown report scaffolding.
"""

import argparse
import json
import os
import sys
import time

from . import budget as budget_mod
from . import elo, families, profiles
from .batch import run_batch
from .build import engine_build_info
from .config import Config, ConfigError
from .openings import STARTPOS_OPENING, load_set
from .seeds import DetRng, derive_seed
from .store import Store

# Every kind of engine error a game record can hold. `internal_error` is a
# bug the engine reported about itself while still answering.
ERROR_KINDS = ("illegal_move", "crash", "no_response", "protocol", "budget", "internal_error")

# Spec "측정 규칙": a match is doubled while its 95% interval straddles a
# criterion line, up to this many games.
MAX_MATCH_GAMES = 1600


# -- command line -----------------------------------------------------------------


def add_common_arguments(parser, default_games):
    parser.add_argument("--games", type=int, default=default_games, help="games per measurement cell")
    parser.add_argument("--jobs", type=int, default=3, help="concurrent games (default 3)")
    parser.add_argument("--seed", type=int, default=2026, help="run seed")
    parser.add_argument("--base-budget", type=int, default=None, help="B (default: configuration)")
    parser.add_argument("--config", default=None, help="path to league.toml")
    parser.add_argument("--db", default=None, help="SQLite file (default: data/<milestone>/<tool>.sqlite)")
    parser.add_argument("--report", default=None, help="report path (default: reports/<milestone>-<tool>[-<family>].md)")
    parser.add_argument("--family", default=None, help="family of the test players (default: as in the profiles)")
    parser.add_argument(
        "--referee-family",
        default=None,
        help="family of the referee (default: the referee profile's, alphabeta). --family never changes the referee",
    )
    parser.add_argument("--openings", default=None, help="opening set JSON (default: configuration)")
    parser.add_argument("--date", default=None, help="date printed in the report (default: today)")
    parser.add_argument("--allow-build-change", action="store_true", help="continue a run with another engine binary")
    parser.add_argument(
        "--allow-stale-openings",
        action="store_true",
        help="measure on an opening set that was not checked by the current referee (the report says so)",
    )
    parser.add_argument("--quiet", action="store_true", help="no progress output")
    return parser


def add_families_argument(parser, default="league", help_text=None):
    """--families: a comma-separated list of families, or "league"/"all"
    for the league list of the configuration ([families] league)."""
    parser.add_argument(
        "--families",
        default=default,
        help=help_text or 'families to measure: comma-separated names, or "league" (default) / "all"',
    )
    return parser


# Families whose measurements belong to milestone 2 (reports/m2-*.md).
MILESTONE2_FAMILIES = (None, "alphabeta", "baseline")


def milestone_of(family):
    """The milestone a tool run belongs to: "m2" for the alpha-beta family
    (and the test family baseline), "m3" for the families of milestone 3."""
    return "m2" if family in MILESTONE2_FAMILIES else "m3"


class Context:
    """Everything a tool needs: configuration, openings, paths, build.

    `milestone` picks the default places of the database and the report
    (data/<milestone>/<tool>.sqlite, reports/<milestone>-<tool>.md); by
    default it follows --family (see `milestone_of`). A milestone 2 tool run
    with --family of a new family writes reports/m3-<tool>-<family>.md.

    --family changes the family of the measured players only. The referee
    stays the configured referee (the alpha-beta referee profile) unless
    --referee-family names another family (milestone 2 tests use it for
    the baseline family).
    """

    def __init__(self, args, tool, milestone=None, uses_openings=True):
        self.args = args
        self.tool = tool
        config = Config.load(args.config)
        # B of the league as configured, before --base-budget.
        self.league_base_budget = config.base_budget
        overrides = {}
        if args.base_budget:
            overrides.setdefault("budget", {})["base_budget"] = int(args.base_budget)
        referee_family = getattr(args, "referee_family", None)
        if referee_family:
            overrides.setdefault("referee", {})["family"] = referee_family
        if overrides:
            config = config.with_overrides(overrides)
        self.config = config
        # One known family name (a typo, "league" or a comma list would
        # otherwise reach the profiles and the engine).
        self.family = families.parse_family(args.family, config) if args.family else None
        self.milestone = milestone or milestone_of(self.family)
        self.run_seed = int(args.seed)
        self.jobs = max(1, int(args.jobs))
        self.quiet = bool(args.quiet)
        self.db_path = args.db or os.path.join(config.root, "data", self.milestone, f"{tool}.sqlite")
        report_name = f"{self.milestone}-{tool}"
        if self.milestone == "m3" and self.family and self.family not in MILESTONE2_FAMILIES:
            report_name += f"-{self.family}"
        self.report_path = args.report or os.path.join(config.root, "reports", f"{report_name}.md")
        self.date = args.date or time.strftime("%Y-%m-%d")
        self.openings_path = args.openings or config.openings_path
        if os.path.exists(self.openings_path):
            self.opening_set = load_set(self.openings_path)
            self.openings = self.opening_set["openings"]
        else:
            self.opening_set = {"meta": {"count": 1, "note": "start position only"}, "openings": [STARTPOS_OPENING]}
            self.openings = [STARTPOS_OPENING]
            print(
                f"warning: opening set {self.openings_path} not found; using the start position only",
                file=sys.stderr,
            )
        self.build = engine_build_info(config.engine_path, config.root)
        self.started = time.monotonic()
        self._profiles = {}
        # A tool that plays no games from the opening set (it asks single
        # positions) does not depend on it.
        self.uses_openings = uses_openings
        self.opening_problems = (
            opening_set_problems(self.opening_set, config, self.build, base_budget=self.league_base_budget)
            if uses_openings
            else []
        )
        if self.opening_problems and not getattr(args, "allow_stale_openings", False):
            raise ConfigError(
                f"opening set {self.openings_path} cannot be used for a measurement: "
                + "; ".join(self.opening_problems)
                + ". Check it with `python -m cec openings --verify` (from league/), generate a new "
                "one, or pass --allow-stale-openings to measure anyway"
            )

    def run_name(self, base, *extra):
        """The name of this tool's run for the current settings.

        A run holds games of one kind only, so its name carries a digest of
        everything that shapes them: the game-shaping configuration (B,
        exchange rates, talent multipliers, adjudication, referee), the run
        seed, the family overrides, the opening set and whatever the tool
        adds in `extra` (referee mode, ...). Running a tool again with the
        same settings resumes its run; with other settings it starts a new
        one instead of reading games that were played differently.
        """
        document = {
            "config": self.config.identity_hash(),
            "seed": self.run_seed,
            "family": self.family,
            "openings": opening_set_digest(self.openings),
            "extra": [str(item) for item in extra],
        }
        digest = profiles.profile_hash(document)[:10]
        return f"{base}-{digest}"

    @property
    def base_budget(self):
        return self.config.base_budget

    def with_base_budget(self, base_budget):
        """The configuration for another B (same everything else)."""
        return self.config.with_base_budget(base_budget)

    def profile(self, name):
        """A test profile from profiles/test, with --family applied."""
        if name not in self._profiles:
            path = os.path.join(self.config.root, "profiles", "test", f"{name}.json")
            profile = profiles.load_profile(path)
            if self.family:
                profile = profiles.with_family(profile, self.family)
            self._profiles[name] = profile
        return json.loads(json.dumps(self._profiles[name]))

    def family_name(self, default="alphabeta"):
        return self.family or default

    def family_profile(self, family, name, label=None):
        """Test profile `name` (profiles/test) played as `family`, named
        "<family>-<name>" (or "<family>-<label>") so that the players of
        several families can be told apart in one run."""
        profile = profiles.with_family(self.profile_plain(name), family)
        return profiles.with_name(profile, f"{family}-{label or name}")

    def profile_plain(self, name):
        """A test profile from profiles/test as it is (no --family)."""
        path = os.path.join(self.config.root, "profiles", "test", f"{name}.json")
        return profiles.load_profile(path)

    def referee_family(self):
        """Family of the referee of this tool's games."""
        try:
            with open(self.config.referee_profile_path, "r", encoding="utf-8-sig") as handle:
                family = json.load(handle).get("family")
        except (OSError, ValueError):
            family = None
        return self.config.referee.get("family") or family or "alphabeta"

    def run(self, jobs, run_name, purpose=None, config=None):
        """Runs a batch into this tool's database with progress output.
        Before the games, notes the expected CPU time of the job list
        (`expected_cpu`, shown at the front of the report): the first list
        of the run and all distinct jobs the run has been given so far. A
        tool that doubles matches calls this again with the longer list; a
        tool that plays one run in several phases (probes, full matches,
        chain steps) calls it with different lists, and both cases count
        every job once."""
        jobs = list(jobs)
        runs = self.__dict__.setdefault("expected_cpu_runs", {})
        self.expected_cpu_first, self.expected_cpu_last = note_expected_cpu(
            runs, jobs, run_name, config or self.config
        )
        progress = None if self.quiet else Progress(run_name)
        summary = run_batch(
            jobs,
            config or self.config,
            self.db_path,
            run_name,
            workers=self.jobs,
            purpose=purpose or self.tool,
            run_seed=self.run_seed,
            progress=progress,
            allow_build_change=self.args.allow_build_change,
        )
        if progress is not None:
            progress.finish(summary)
        broken = [f for f in summary["failures"] if f["kind"] == "config"]
        if broken:
            # A job the engine cannot play at all (unknown family, missing
            # binary, bad profile) is a set-up error, not a measurement.
            raise ConfigError(
                f"{len(broken)} job(s) of run {run_name!r} could not be played; first: "
                f"{broken[0]['job_id']}: {broken[0]['detail']}"
            )
        return summary

    def store(self):
        return Store(self.db_path)

    def elapsed(self):
        return time.monotonic() - self.started


class Progress:
    """Prints a progress line every few seconds."""

    def __init__(self, label, interval=5.0, stream=None):
        self.label = label
        self.interval = interval
        self.stream = stream or sys.stderr
        self.started = time.monotonic()
        self.last = 0.0
        self.played = 0
        self.failed = 0
        self.errors = 0
        self.results = {"1-0": 0, "0-1": 0, "1/2-1/2": 0}

    def __call__(self, done, total, outcome):
        if outcome["ok"]:
            self.played += 1
            result = outcome["result"]
            self.results[result["result"]] = self.results.get(result["result"], 0) + 1
            self.errors += len(result.get("errors") or [])
        else:
            self.failed += 1
        now = time.monotonic()
        if now - self.last < self.interval and done != total:
            return
        self.last = now
        elapsed = now - self.started
        rate = self.played / elapsed if elapsed > 0 else 0.0
        remaining = (total - done) / rate if rate > 0 else 0.0
        print(
            f"[{self.label}] {done}/{total}  +{self.results['1-0']} ={self.results['1/2-1/2']} "
            f"-{self.results['0-1']}  errors {self.errors}  failed {self.failed}  "
            f"{rate * 60:.1f} games/min  eta {remaining / 60:.1f} min",
            file=self.stream,
            flush=True,
        )

    def finish(self, summary):
        print(
            f"[{self.label}] done: {summary['played']} played, {summary['skipped']} skipped, "
            f"{summary['failed']} failed in {summary['wall_s']:.1f}s",
            file=self.stream,
            flush=True,
        )


# -- jobs -------------------------------------------------------------------------


def as_player(profile, **fields):
    """A node-clock player spec for a profile, with optional extra fields
    (budget_mult_permille, talent_mult_permille, ...)."""
    spec = {"profile": profile}
    spec.update({k: v for k, v in fields.items() if v is not None})
    return spec


def player_name(spec):
    if "profile" in spec:
        return spec.get("name") or spec["profile"].get("name", "player")
    return spec.get("name", "player")


def opening_set_digest(openings):
    """Hash of the positions of an opening set, in order."""
    return profiles.profile_hash([opening.get("fen") for opening in openings])


def opening_set_problems(opening_set, config, build, base_budget=None):
    """Why an opening set must not be measured on (a list of texts; empty
    when it is fine). The spec keeps an opening only when the referee scores
    it within +-0.5 pawns, so the set has to be generated or checked by the
    referee that is in use: the same family, the same engine binary and the
    same referee nodes (8 B of the league's B, `base_budget`; by default the
    B of `config`). A tool that plays at another B with --base-budget still
    uses the league's set, so the league's B is what counts."""
    meta = opening_set.get("meta") or {}
    if meta.get("note") == "start position only":
        return []
    problems = []
    league_b = int(base_budget if base_budget is not None else config.base_budget)
    wanted = int(config.openings.get("final_factor", 8)) * league_b
    nodes = meta.get("verified_final_nodes") if meta.get("verified_binary") else meta.get("final_nodes")
    if nodes != wanted:
        problems.append(
            f"it was checked with {nodes if nodes is not None else 'unknown'} referee nodes, "
            f"the league's B {league_b:,} needs {wanted:,}"
        )
    try:
        with open(config.referee_profile_path, "r", encoding="utf-8-sig") as handle:
            referee_family = json.load(handle).get("family")
    except (OSError, ValueError):
        referee_family = None
    referee_family = config.referee.get("family") or referee_family
    made_by = meta.get("referee_family")
    if made_by != referee_family:
        problems.append(f"it was made by a {made_by!r} referee, the referee in use is {referee_family!r}")
    checked = meta.get("verified_binary") or meta.get("engine_binary")
    if checked != build["binary_sha256"]:
        problems.append(
            f"it was last checked with engine binary {str(checked)[:12]}..., "
            f"the binary in use is {build['binary_sha256'][:12]}..."
        )
    return problems


def max_match_games(openings, limit=MAX_MATCH_GAMES):
    """Largest number of games a match can have: two per opening (a match
    never uses an opening twice), and never more than `limit`."""
    return min(int(limit), 2 * len(openings))


def interval_straddles(low, high, line):
    """True when the 95% interval [low, high] contains `line`. An unknown
    interval (too few games) straddles every line."""
    if low is None or high is None:
        return True
    return low <= line <= high


def extended_games(planned, low, high, lines, openings, limit=MAX_MATCH_GAMES):
    """The spec's extension rule for one match.

    While the 95% interval [low, high] of the judged value straddles one of
    the criterion `lines`, the number of games is doubled, up to `limit`
    (1,600) and up to what the opening set allows. Returns the new number of
    games, or None when the match is to be judged as it stands.
    """
    ceiling = max_match_games(openings, limit)
    ceiling -= ceiling % 2
    if planned >= ceiling:
        return None
    if not any(interval_straddles(low, high, line) for line in lines):
        return None
    return min(ceiling, planned * 2)


def extension_verdict(planned, low, high, lines, openings, limit=MAX_MATCH_GAMES):
    """Korean note for a report when a match had to be judged although its
    interval still straddles a criterion line ("" otherwise)."""
    if not any(interval_straddles(low, high, line) for line in lines):
        return ""
    ceiling = max_match_games(openings, limit)
    if planned >= limit:
        return f"구간이 기준선에 걸친 채 상한 {limit:,}판에 닿음"
    if planned >= ceiling - ceiling % 2:
        return f"구간이 기준선에 걸쳤지만 오프닝이 {len(openings)}개뿐이라 {planned:,}판에서 멈춤"
    return "구간이 기준선에 걸침"


def opening_order(run_seed, match, count):
    """A seeded order of the opening indices for one match."""
    order = list(range(count))
    DetRng(derive_seed(run_seed, match, "openings")).shuffle(order)
    return order


def pair_jobs(match, player_a, player_b, games, openings, run_seed, first_game=0, **fields):
    """Jobs for games [first_game, games) of a match between two players.

    Games 2k and 2k+1 form a pair on one opening with colours swapped, and
    no opening is used twice in a match (spec: "겹치지 않는 오프닝"): a match
    of more than two games per opening is refused. Reusing an opening would
    be worse than a formal flaw, because two players without noise (the
    perfect player, an awakened talent, the referee) repeat the earlier
    pair move for move whatever the seed, and the copy would be counted as
    new evidence. The seed of a game depends only on (run seed, match, game
    index), so extending a match later (400 -> 800 -> 1,600 games) keeps
    the earlier games unchanged.
    """
    if games > 2 * len(openings):
        raise ConfigError(
            f"match {match!r}: {games} games need {(games + 1) // 2} different openings, "
            f"the set has {len(openings)}"
        )
    order = opening_order(run_seed, match, len(openings))
    jobs = []
    for game in range(first_game, games):
        pair = game // 2
        a_white = game % 2 == 0
        opening = openings[order[pair]]
        job = {
            "job_id": f"{match}/{pair:05d}{'a' if a_white else 'b'}",
            "white": player_a if a_white else player_b,
            "black": player_b if a_white else player_a,
            "opening": {"fen": opening["fen"], "id": opening.get("id")},
            "seed": derive_seed(run_seed, match, game),
            "meta": {"match": match, "pair": pair, "a": "w" if a_white else "b"},
        }
        job.update(fields)
        jobs.append(job)
    return jobs


# -- reading results ----------------------------------------------------------------


def match_games(store, run_id, match):
    """Stored games of one match (rows with parsed meta), in job order."""
    rows = store.games(run_id, "job_id LIKE ?", (match + "/%",))
    for row in rows:
        row["meta"] = json.loads(row.get("meta_json") or "{}")
    return [row for row in rows if row["meta"].get("match") == match]


def match_clusters(games):
    """Scores of player A grouped by opening pair."""
    clusters = {}
    for game in games:
        meta = game["meta"]
        score = elo.score_of_result(game["result"], meta.get("a") == "w")
        clusters.setdefault(meta.get("pair"), []).append(score)
    return [clusters[key] for key in sorted(clusters)]


def match_stats(store, run_id, match):
    """`elo.match_stats` of player A in a stored match."""
    return elo.match_stats(match_clusters(match_games(store, run_id, match)))


def planned_stats(store, run_id, match, games):
    """(`elo.match_stats` of player A, game rows) over the first `games`
    games of a stored match only (a database may hold more games of the
    match from an earlier, longer run)."""
    rows = [g for g in match_games(store, run_id, match) if g["meta"].get("pair", 0) < games // 2]
    return elo.match_stats(match_clusters(rows)), rows


def fit_matches(matches, anchor=None, prior_games=0.5):
    """One maximum-likelihood rating fit over matches given as
    (player a, player b, match stats); see `elo.fit_ratings`."""
    results = [(a, b, s["wins"], s["draws"], s["losses"]) for a, b, s in matches if s["games"]]
    return elo.fit_ratings(results, anchor=anchor, prior_games=prior_games), results


def rating_text(fit, player, reference):
    """'+35 [+5, +66]' of player minus reference in a rating fit."""
    if player not in fit["ratings"] or reference not in fit["ratings"]:
        return "-"
    diff, se = elo.rating_difference(fit, player, reference)
    if se is None:
        return f"{diff:+.0f}"
    return f"{diff:+.0f} [{diff - elo.Z95 * se:+.0f}, {diff + elo.Z95 * se:+.0f}]"


def error_summary(store, run_id):
    """Engine-error counts of a run: {kind: count} plus failed jobs."""
    counts = {kind: 0 for kind in ERROR_KINDS}
    for row in store.errors(run_id=run_id):
        counts[row["kind"]] = counts.get(row["kind"], 0) + 1
    counts["failed_jobs"] = len(store.failures(run_id))
    replayed = store.db.execute(
        "SELECT COUNT(*) FROM games WHERE run_id = ? AND attempts > 1", (run_id,)
    ).fetchone()[0]
    counts["replayed_games"] = replayed
    return counts


def termination_counts(games):
    counts = {}
    for game in games:
        counts[game["termination"]] = counts.get(game["termination"], 0) + 1
    return dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))


def check_bookkeeping(store, game, strict_allowance=False):
    """Re-checks the node bookkeeping of one stored game, move by move.

    For each node-clock side: the reported nodes never exceed the budget
    that was left, and the stored remainder equals
    previous - nodes + increment. A book move must report 0 nodes. With
    `strict_allowance` the nodes are also compared with the engine's
    per-move allowance min(remaining, remaining / k + increment).
    Returns a list of violation strings (empty when all is well).
    """
    budgets = json.loads(game["budgets_json"]) if "budgets_json" in game else game["budgets"]
    violations = []
    state = {}
    for side, key in (("w", "white"), ("b", "black")):
        info = budgets[key]
        if info.get("clock") == "node_clock":
            habit = 0
            profile = store.get_profile(game[f"{key}_hash"]) if strict_allowance else None
            if profile is not None:
                habit = profiles.effective_budget_habit(profile)
            state[side] = {"remaining": info["base"], "inc": info["inc"], "habit": habit}
    for move in store.moves(game["id"]):
        side = move["side"]
        if side not in state:
            continue
        s = state[side]
        nodes = move["nodes"]
        where = f"{game['job_id']} ply {move['ply']}"
        if nodes is None or nodes < 0:
            violations.append(f"{where}: no node count")
            continue
        if nodes > s["remaining"]:
            violations.append(f"{where}: {nodes} nodes with {s['remaining']} remaining")
        if move["book"] and nodes != 0:
            violations.append(f"{where}: book move reported {nodes} nodes")
        if strict_allowance and not move["book"]:
            allowance = budget_mod.move_allowance(s["remaining"], s["inc"], s["habit"])
            if nodes > allowance:
                violations.append(f"{where}: {nodes} nodes above the allowance {allowance}")
        expected = s["remaining"] - nodes + s["inc"]
        if move["remaining"] != expected:
            violations.append(f"{where}: remaining {move['remaining']} stored, {expected} expected")
        s["remaining"] = expected
    return violations


def timing_summary(games):
    """Wall time and node totals of a list of game rows."""
    wall_ms = sum(g.get("wall_ms") or 0 for g in games)
    cpu_known = [g["cpu_ms"] for g in games if g.get("cpu_ms") is not None]
    cpu_ms = sum(cpu_known) if len(cpu_known) == len(games) and games else None
    player_nodes = sum((g.get("white_nodes") or 0) + (g.get("black_nodes") or 0) for g in games)
    referee_nodes = sum(g.get("referee_nodes_total") or 0 for g in games)
    count = len(games)
    return {
        "games": count,
        "wall_s": wall_ms / 1000.0,
        "per_game_s": wall_ms / 1000.0 / count if count else 0.0,
        "cpu_s": None if cpu_ms is None else cpu_ms / 1000.0,
        "cpu_per_game_s": None if cpu_ms is None or not count else cpu_ms / 1000.0 / count,
        "player_nodes": player_nodes,
        "referee_nodes": referee_nodes,
        "nps": (player_nodes + referee_nodes) / (wall_ms / 1000.0) if wall_ms else 0.0,
        "plies": sum(g["plies"] for g in games) / count if count else 0.0,
    }


# -- reports ------------------------------------------------------------------------


def tool_title(ctx, m2_title, subject):
    """Report title of a tool that serves both milestones: the milestone 2
    title for the alpha-beta family, "마일스톤 3 <family> <subject>" for a
    family of milestone 3."""
    if ctx.milestone == "m2":
        return m2_title
    return f"마일스톤 3 {families.family_ko(ctx.family_name())} {subject}"


def markdown_table(headers, rows):
    lines = ["| " + " | ".join(str(h) for h in headers) + " |"]
    lines.append("|" + "|".join(["---"] * len(headers)) + "|")
    for row in rows:
        lines.append("| " + " | ".join(str(cell) for cell in row) + " |")
    return lines


def format_rates(config):
    rates = config.exchange_rates()
    return ", ".join(f"{name} {value / 1000:g}" for name, value in rates.items() if name != "default")


def display_path(path, root):
    """Path relative to the repository when it lies inside it."""
    absolute = os.path.abspath(path)
    base = os.path.abspath(root)
    if absolute == base or absolute.startswith(base + os.sep):
        return os.path.relpath(absolute, base).replace(os.sep, "/")
    return absolute


# Nodes per second assumed by the CPU estimate (one engine process; the
# families measure about 1.1 to 1.7 million).
ESTIMATE_NPS = 1_200_000
# Share of the positions the on-demand referee evaluates (estimate).
ESTIMATE_ON_DEMAND_SHARE = 0.15


def expected_game_nodes(job, config):
    """Rough node count of one game: each node-clock player spends its
    increments and the share of its base that the allowance rule
    (remaining / 30 + increment per move) uses up in `average_moves` own
    moves, and the referee evaluates every position (every-move mode) or
    about `ESTIMATE_ON_DEMAND_SHARE` of them."""
    moves = config.average_moves
    base_b = job.get("base_budget")
    total = 0
    averages = []
    for side in ("white", "black"):
        spec = job.get(side) or {}
        if "profile" not in spec:
            total += int(spec.get("nodes_per_move", 0)) * moves
            continue
        b = budget_mod.player_budget(
            spec["profile"],
            config,
            base_budget=base_b,
            extra_permille=spec.get("budget_mult_permille", 1000),
            talent_permille=spec.get("talent_mult_permille"),
        )
        averages.append(b["average"])
        used_base = b["base"] * (1.0 - (29.0 / 30.0) ** moves)
        total += int(used_base + b["inc"] * moves)
    referee = int(job.get("referee_nodes") or budget_mod.referee_budget(config, base_b, averages))
    share = 1.0 if job.get("referee_mode", "on_demand") == "every_move" else ESTIMATE_ON_DEMAND_SHARE
    return total + int(2 * moves * referee * share)


def expected_cpu_seconds(jobs, config):
    """Expected CPU seconds of a job list (see `expected_game_nodes`)."""
    try:
        nodes = sum(expected_game_nodes(job, config) for job in jobs)
    except (KeyError, TypeError, ValueError, ConfigError):
        return None
    return nodes / ESTIMATE_NPS


def note_expected_cpu(runs, jobs, run_name, config):
    """Records a job list given to run `run_name` in `runs` (a dict kept per
    tool) and returns the totals over all runs: (games, CPU seconds) of the
    first list of each run, and of all distinct jobs each run has been
    given (by job id)."""
    entry = runs.setdefault(run_name, {"first": (len(jobs), expected_cpu_seconds(jobs, config)), "seen": {}})
    for index, job in enumerate(jobs):
        key = job.get("job_id") if isinstance(job, dict) else None
        entry["seen"][key if key is not None else (len(entry["seen"]), index)] = job
    seen = list(entry["seen"].values())
    entry["last"] = (len(seen), expected_cpu_seconds(seen, config))
    # Totals over the runs of the tool (some tools play several runs).
    return (
        _sum_estimates(e["first"] for e in runs.values()),
        _sum_estimates(e["last"] for e in runs.values()),
    )


def _sum_estimates(items):
    items = list(items)
    if any(seconds is None for _, seconds in items):
        return (sum(n for n, _ in items), None)
    return (sum(n for n, _ in items), sum(seconds for _, seconds in items))


def _hours_text(seconds):
    hours = seconds / 3600
    return f"{hours:,.2f} CPU-시간" if hours >= 0.1 else f"{seconds / 60:,.1f} CPU-분"


def expected_cpu_text(ctx):
    """The "expected CPU time" row of a report (None before any run)."""
    first = getattr(ctx, "expected_cpu_first", None)
    last = getattr(ctx, "expected_cpu_last", None)
    if first is None or first[1] is None:
        return None
    unit = getattr(ctx, "expected_cpu_unit", "판")
    text = f"{_hours_text(first[1])} ({first[0]:,}{unit})"
    if last is not None and last[1] is not None and last[0] != first[0]:
        text += f", 실행 중 대국이 늘어난 뒤 {_hours_text(last[1])} ({last[0]:,}{unit})"
    return text + (
        f". 대국 전 어림: 선수 예산과 심판 노드의 합 ÷ 초당 {ESTIMATE_NPS:,} 노드"
        f"(필요할 때만 부르는 심판은 포지션의 {ESTIMATE_ON_DEMAND_SHARE * 100:.0f}%로 셈). 실제 값은 끝의 계산량 절"
    )


def header_lines(title, ctx, games, extra=None, base_budget=None):
    """The common head of a report: build hash, B, exchange rates, games,
    the expected CPU time (spec "계산량": at the front of the report)."""
    opening_meta = ctx.opening_set.get("meta", {})
    if isinstance(base_budget, str):
        budget_text = base_budget
    else:
        budget_text = f"{base_budget if base_budget is not None else ctx.base_budget:,} 노드"
    rows = [
        ("작성일", ctx.date),
        ("엔진 빌드 해시", f"`{ctx.build['label']}` (바이너리 SHA-256 `{ctx.build['binary_sha256'][:16]}`)"),
        ("기준 예산 B", budget_text),
        ("가문 환율", format_rates(ctx.config)),
        ("판 수", f"{games:,}"),
        ("예상 CPU 시간", expected_cpu_text(ctx) or "-"),
        ("실행 시드", str(ctx.run_seed)),
        (
            "오프닝 모음",
            "쓰지 않음 (대국 없이 포지션만 물음)"
            if not getattr(ctx, "uses_openings", True)
            else f"`{display_path(ctx.openings_path, ctx.config.root)}` ({len(ctx.openings)}개, "
            f"심판 가문 {opening_meta.get('referee_family', '?')})"
            + (
                " **주의: 지금 심판으로 확인하지 않은 모음입니다 (" + "; ".join(ctx.opening_problems) + ")**"
                if ctx.opening_problems
                else ""
            ),
        ),
        ("동시 경기 수", str(ctx.jobs)),
    ]
    if ctx.family:
        rows.append(("가문 지정", f"시험 선수의 가문을 `{ctx.family}`(으)로 바꿔서 측정"))
    rows.append(("심판 가문", f"`{ctx.referee_family()}`"))
    for item in extra or []:
        rows.append(item)
    lines = [f"# {title}", ""]
    lines.extend(markdown_table(["항목", "값"], rows))
    lines.append("")
    return lines


def cost_lines(games):
    """The computation-cost paragraph every report carries."""
    t = timing_summary(games)
    if not t["games"]:
        return []
    lines = [
        "## 계산량",
        "",
        f"- 대국 {t['games']:,}판, 판당 평균 {t['plies']:.1f}수, 판당 평균 {t['per_game_s']:.2f}초(벽시계)",
    ]
    if t["cpu_s"] is not None:
        lines.append(
            f"- CPU 시간 합계 {t['cpu_s']:,.0f}초 = {t['cpu_s'] / 3600:.2f} CPU-시간 "
            f"(엔진 프로세스와 실행기 포함, 판당 {t['cpu_per_game_s']:.2f}초)"
        )
    lines += [
        f"- 경기 시간 합계(벽시계) {t['wall_s']:,.0f}초 = {t['wall_s'] / 3600:.2f}시간. "
        "한 판 안에서는 프로세스 하나만 차례로 계산하므로, PC가 한가하면 CPU 시간과 거의 같습니다",
        f"- 선수 노드 합계 {t['player_nodes']:,}, 심판 노드 합계 {t['referee_nodes']:,}, "
        f"벽시계 기준 평균 초당 {t['nps']:,.0f} 노드",
        "",
    ]
    return lines


def write_report(path, lines):
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines).rstrip("\n") + "\n")
    print(f"report written to {path}")


def fmt_pct(value, digits=1):
    return "-" if value is None else f"{value * 100:.{digits}f}%"


def fmt_num(value, digits=0):
    return "-" if value is None else f"{value:.{digits}f}"


def parser_for(description, default_games):
    parser = argparse.ArgumentParser(description=description)
    return add_common_arguments(parser, default_games)


def fail(message):
    raise ConfigError(message)
