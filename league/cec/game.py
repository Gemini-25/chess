"""One game between two players on the node clock, with the referee.

A game is described by a job (a JSON-serialisable dict):

    {"job_id": "pair/000012/a",
     "white": <player>, "black": <player>,
     "opening": {"fen": "...", "id": 12},
     "seed": 1234,
     "base_budget": 20000,             # B; default: configuration
     "tournament": "league",           # name or permille
     "referee_mode": "every_move",     # "on_demand" | "off"
     "armageddon": false,
     "prefix_moves": [],               # moves already played from the FEN
     "adjudication": {...},            # overrides of the configuration
     "detect_events": true,            # only with the every-move referee
     "record_lines": false,            # keep the intermediate info lines
     "referee_profile": {...},         # default: the configured referee
     "referee_nodes": null}            # default: the budget formula

A player is {"profile": {...}} for a CEC engine on the node clock. Optional
keys: "clock" ("node_clock" | "fixed_nodes" with "nodes_per_move" | "go"
with a literal "go" argument string), "budget_mult_permille",
"talent_mult_permille", "draw_score", "command" (another executable),
"options" (extra UCI options), and "kind": "uci" for a foreign engine such
as Stockfish (no profile, no node clock).

Flow of one move (interface contract item 3):

    position fen <opening> moves <game moves>
    go wtime <w> btime <b> winc <wi> binc <bi>        (NodeClock=true)

The node count of the last info line before `bestmove` is subtracted from
the mover's budget and the increment is added. A count above the remaining
budget loses on budget. The referee process is the rules authority (`legal`,
`status`) and, depending on the referee mode, the evaluator.

Engine errors: an illegal move loses at once. No response within the
wall-clock watchdog, a crash or an unintelligible answer may be the PC's
fault, so the game is replayed once from the start with the same seed; a
second failure loses the game. A referee failure is replayed the same way
and then aborts the game (`GameAborted`), because nobody is to blame. An
`info string internal error ...` line of an engine that still answers with
a legal move is recorded as an engine error of kind `internal_error`; the
game goes on (engine interface, section 6).

Plies of the game: the draw adjudication ("after 80 plies") and the move cap
("at most 500 plies") count the moves of the whole game, the opening
included. The number of plies before the opening position is read from its
FEN (`opening_plies`).
"""

import hashlib
import os
import time

from . import budget as budget_mod
from . import profiles
from .adjudication import Adjudicator, AdjudicationSettings
from .build import engine_build_info
from .config import REFEREE_MODES, ConfigError
from .events import EventDetector, EventSettings, accuracy_loss
from .uci import MATE_CP, EngineFailure, UciEngine, score_to_cp

WHITE = "w"
BLACK = "b"
SIDES = (WHITE, BLACK)
SIDE_NAMES = {WHITE: "white", BLACK: "black"}

RESULT_WHITE = "1-0"
RESULT_BLACK = "0-1"
RESULT_DRAW = "1/2-1/2"

STARTPOS_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"

# Terminations decided by the rules.
RULE_DRAWS = ("stalemate", "draw_insufficient", "draw_50move", "draw_repetition")
# Terminations that are engine errors.
ERROR_TERMINATIONS = ("illegal_move", "budget", "no_response", "crash", "protocol")
# An engine error that does not end the game: the engine reported a bug of
# its own and went on with a legal move.
INTERNAL_ERROR = "internal_error"
INTERNAL_ERROR_PREFIX = "internal error"

MAX_ATTEMPTS = 2

CLOCK_NODE = "node_clock"
CLOCK_FIXED = "fixed_nodes"
CLOCK_GO = "go"


class GameAborted(Exception):
    """The game could not be completed and nobody lost (referee failure)."""


def other(side):
    return BLACK if side == WHITE else WHITE


def opening_plies(fen):
    """Plies played before the position `fen`, from its move number and
    side to move (0 for the chess starting position)."""
    fields = fen.split()
    try:
        fullmove = int(fields[5]) if len(fields) > 5 else 1
    except ValueError:
        fullmove = 1
    black_to_move = len(fields) > 1 and fields[1] == "b"
    return max(0, 2 * (max(1, fullmove) - 1) + (1 if black_to_move else 0))


def sign_of(side):
    return 1 if side == WHITE else -1


class _PlayerFailure(Exception):
    def __init__(self, side, kind, detail, ply):
        super().__init__(f"{SIDE_NAMES[side]} {kind} at ply {ply}: {detail}")
        self.side = side
        self.kind = kind
        self.detail = detail
        self.ply = ply


class _RefereeFailure(Exception):
    def __init__(self, kind, detail, ply):
        super().__init__(f"referee {kind} at ply {ply}: {detail}")
        self.kind = kind
        self.detail = detail
        self.ply = ply


# -- jobs ---------------------------------------------------------------------


def normalize_player(spec, config):
    """Validates a player spec and fills in the defaults."""
    if not isinstance(spec, dict):
        raise ConfigError("a player must be a JSON object")
    if "profile" not in spec and "command" not in spec and spec.get("kind") != "uci":
        # A bare profile is accepted as a player.
        spec = {"profile": spec}
    kind = spec.get("kind") or ("cec" if "profile" in spec else "uci")
    if kind not in ("cec", "uci"):
        raise ConfigError(f"unknown player kind {kind!r}")
    player = {"kind": kind}
    if kind == "cec":
        profile = spec.get("profile")
        if not isinstance(profile, dict):
            raise ConfigError("a CEC player needs a profile object")
        # The engine repairs a bad profile silently (and plays a profile
        # without a family as `baseline`); the runner refuses it instead, so
        # that the stored profile is the one that was played.
        profiles.validate_profile(profile)
        player["profile"] = profile
        player["name"] = str(spec.get("name") or profile.get("name") or "player")
        player["clock"] = spec.get("clock", CLOCK_NODE)
    else:
        if not spec.get("command"):
            raise ConfigError("a UCI player needs a command")
        player["name"] = str(spec.get("name") or "uci-engine")
        player["clock"] = spec.get("clock", CLOCK_GO if spec.get("go") else CLOCK_FIXED)
        if player["clock"] == CLOCK_NODE:
            raise ConfigError("a foreign UCI player cannot use the node clock")
    if player["clock"] not in (CLOCK_NODE, CLOCK_FIXED, CLOCK_GO):
        raise ConfigError(f"unknown clock {player['clock']!r}")
    if player["clock"] == CLOCK_FIXED:
        nodes = spec.get("nodes_per_move")
        if isinstance(nodes, bool) or not isinstance(nodes, int) or nodes < 1:
            raise ConfigError("fixed_nodes needs a positive nodes_per_move")
        player["nodes_per_move"] = nodes
    if player["clock"] == CLOCK_GO:
        if not isinstance(spec.get("go"), str) or not spec["go"].strip():
            raise ConfigError("clock 'go' needs a go argument string")
        player["go"] = spec["go"].strip()
    command = spec.get("command")
    if command:
        player["command"] = [str(part) for part in ([command] if isinstance(command, str) else command)]
    player["options"] = dict(spec.get("options") or {})
    player["budget_mult_permille"] = int(spec.get("budget_mult_permille", 1000))
    talent = spec.get("talent_mult_permille")
    player["talent_mult_permille"] = None if talent is None else int(talent)
    player["draw_score"] = int(spec.get("draw_score", 0))
    if spec.get("move_timeout_s") is not None:
        player["move_timeout_s"] = float(spec["move_timeout_s"])
    return player


def player_identity(player):
    """What the profiles table stores for a player: the profile itself for
    a CEC player, the launch description for a foreign engine.

    A CEC player that is started with another executable, extra UCI
    options or another clock than the node clock is not the same player as
    the plain profile: those settings are part of its identity (and of its
    hash), under the key `runner`.
    """
    if player["kind"] == "cec":
        extra = {}
        if player.get("command"):
            extra["command"] = list(player["command"])
        if player.get("options"):
            extra["options"] = {str(k): player["options"][k] for k in sorted(player["options"])}
        if player["clock"] != CLOCK_NODE:
            extra["clock"] = player["clock"]
            if "nodes_per_move" in player:
                extra["nodes_per_move"] = player["nodes_per_move"]
            if "go" in player:
                extra["go"] = player["go"]
        if not extra:
            return player["profile"]
        identity = dict(player["profile"])
        identity["runner"] = extra
        return identity
    identity = {
        "kind": "uci",
        "name": player["name"],
        "command": player.get("command", []),
        "options": player.get("options", {}),
        "clock": player["clock"],
    }
    if "nodes_per_move" in player:
        identity["nodes_per_move"] = player["nodes_per_move"]
    if "go" in player:
        identity["go"] = player["go"]
    return identity


def normalize_job(job, config):
    """Validates a job and fills in every default from the configuration."""
    if not isinstance(job, dict):
        raise ConfigError("a job must be a JSON object")
    opening = job.get("opening") or {}
    if isinstance(opening, str):
        opening = {"fen": opening}
    fen = opening.get("fen") or job.get("opening_fen") or STARTPOS_FEN
    if fen == "startpos":
        fen = STARTPOS_FEN
    fields = fen.split()
    if len(fields) < 2 or fields[1] not in ("w", "b"):
        raise ConfigError(f"invalid opening FEN {fen!r}")
    mode = job.get("referee_mode") or config.referee_mode
    if mode not in REFEREE_MODES:
        raise ConfigError(f"unknown referee mode {mode!r}")
    seed = job.get("seed", 0)
    if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed < (1 << 63):
        # Below 2**63 so that the seed fits a signed SQLite INTEGER.
        raise ConfigError("seed must be an integer in [0, 2**63)")
    base_budget = job.get("base_budget")
    if base_budget is None:
        base_budget = config.base_budget
    if isinstance(base_budget, bool) or not isinstance(base_budget, int) or base_budget < 1:
        raise ConfigError("base_budget must be a positive integer")
    adjudication = dict(config.adjudication)
    adjudication.update(job.get("adjudication") or {})
    if mode == "off":
        # Without a referee score nothing can be adjudicated.
        adjudication["resign_plies"] = 0
        adjudication["draw_plies"] = 0
    tournament = job.get("tournament")
    referee_profile = job.get("referee_profile")
    if referee_profile is not None:
        profiles.validate_profile(referee_profile)
    return {
        "job_id": str(job.get("job_id", "game")),
        "white": normalize_player(job.get("white"), config),
        "black": normalize_player(job.get("black"), config),
        "opening": {
            "fen": fen,
            "id": opening.get("id"),
            "moves": opening.get("moves"),
            "plies": opening_plies(fen),
        },
        "prefix_moves": [str(m) for m in (job.get("prefix_moves") or [])],
        "seed": seed,
        "base_budget": base_budget,
        "tournament": tournament,
        "tournament_permille": config.tournament_permille(tournament),
        "referee_mode": mode,
        "armageddon": bool(job.get("armageddon", False)),
        "adjudication": AdjudicationSettings(adjudication).as_dict(),
        "detect_events": bool(job.get("detect_events", True)) and mode == "every_move",
        "referee_profile": job.get("referee_profile"),
        "referee_nodes": job.get("referee_nodes"),
        # Keep every info line of a move (`record["lines"]`, the spectator's
        # "reading" view). Not part of the job hash: it changes what is
        # recorded, never what is played or judged.
        "record_lines": bool(job.get("record_lines", False)),
        "meta": job.get("meta") or {},
    }


def job_hash(job, config):
    """SHA-256 of everything that decides how a job is played and judged:
    the normalized job (players, opening, seed, budgets, referee mode,
    adjudication) and the game-shaping part of the configuration. The job
    id, the meta block, the opening's label and `record_lines` are left
    out. A stored game carries this hash, so a batch can tell a finished
    job from a job that only has the same id (other budget, other profile,
    other multiplier).
    """
    normal = job if "tournament_permille" in job and "adjudication" in job else normalize_job(job, config)
    referee = normal.get("referee_profile") or _base_referee_profile(config)
    document = {
        "white": normal["white"],
        "black": normal["black"],
        "opening_fen": normal["opening"]["fen"],
        "prefix_moves": normal["prefix_moves"],
        "seed": normal["seed"],
        "base_budget": normal["base_budget"],
        "tournament_permille": normal["tournament_permille"],
        "referee_mode": normal["referee_mode"],
        "armageddon": normal["armageddon"],
        "adjudication": normal["adjudication"],
        "detect_events": normal["detect_events"],
        "referee_profile": referee,
        "referee_nodes": normal["referee_nodes"],
        "config": config.identity(),
    }
    return hashlib.sha256(profiles.canonical_json(document).encode("ascii")).hexdigest()


_REFEREE_CACHE = {}


def _base_referee_profile(config):
    path = config.referee_profile_path
    if path not in _REFEREE_CACHE:
        _REFEREE_CACHE[path] = profiles.load_profile(path)
    profile = dict(_REFEREE_CACHE[path])
    family = config.referee.get("family")
    if family:
        profile["family"] = family
    return profile


# -- engines ------------------------------------------------------------------


def _check_setup_notes(name, notes):
    """Raises on notes that mean the engine did not take its settings as
    they were sent: a rejected profile or option, and also a repaired one
    (`profile: ... clamped`, `Hash clamped to ...`). A game played with
    repaired settings would not be the game its record describes."""
    for note in notes:
        lowered = note.lower()
        if (
            lowered.startswith("profile")
            or lowered.startswith("unknown option")
            or lowered.startswith("setoption")
            or " clamped to " in lowered
        ):
            raise ConfigError(f"{name}: engine did not accept its settings as sent: {note}")


def _configure_cec(engine, config, profile, seed, base_budget, draw_score, options):
    engine.set_option("NodeClock", True)
    hash_mb = config.engine.get("hash_mb")
    if hash_mb and engine.has_option("Hash"):
        engine.set_option("Hash", int(hash_mb))
    if engine.has_option("BaseBudget"):
        engine.set_option("BaseBudget", int(base_budget))
    engine.set_option("Profile", profiles.canonical_json(profile))
    engine.set_option("Seed", int(seed))
    engine.set_option("DrawScore", int(draw_score))
    for name, value in options.items():
        engine.set_option(name, value)
    engine.new_game()
    notes = engine.is_ready()
    _check_setup_notes(engine.name, notes)
    return notes


class _Player:
    """One side of the game: the spec, the budget and the engine process."""

    def __init__(self, side, spec, job, config):
        self.side = side
        self.spec = spec
        self.config = config
        self.job = job
        self.name = spec["name"]
        self.kind = spec["kind"]
        self.clock = spec["clock"]
        self.identity = player_identity(spec)
        self.hash = profiles.profile_hash(self.identity)
        self.engine = None
        self.notes = []
        self.budget = None
        self.remaining = None
        self.inc = 0
        self.nodes_used = 0
        self.draw_score = spec["draw_score"]
        arm = config.armageddon
        armageddon_permille = 1000
        if job["armageddon"]:
            if side == BLACK:
                armageddon_permille = int(round(float(arm.get("black_budget", 0.75)) * 1000))
                self.draw_score = int(arm.get("black_draw_score", 10000))
            else:
                self.draw_score = int(arm.get("white_draw_score", -10000))
        if self.clock == CLOCK_NODE:
            self.budget = budget_mod.player_budget(
                spec["profile"],
                config,
                base_budget=job["base_budget"],
                tournament=job["tournament_permille"],
                extra_permille=spec["budget_mult_permille"],
                talent_permille=spec["talent_mult_permille"],
                armageddon_permille=armageddon_permille,
            )
            self.remaining = self.budget["base"]
            self.inc = self.budget["inc"]

    def describe_budget(self):
        info = {"clock": self.clock, "draw_score": self.draw_score}
        if self.budget is not None:
            info.update(self.budget)
        if self.clock == CLOCK_FIXED:
            info["nodes_per_move"] = self.spec["nodes_per_move"]
        if self.clock == CLOCK_GO:
            info["go"] = self.spec["go"]
        return info

    def start(self):
        cfg = self.config.engine
        command = self.spec.get("command") or [self.config.engine_path]
        self.engine = UciEngine(
            command,
            name=f"{SIDE_NAMES[self.side]}:{self.name}",
            startup_timeout=float(cfg.get("startup_timeout_s", 20.0)),
            command_timeout=float(cfg.get("command_timeout_s", 20.0)),
        )
        self.engine.start()
        if self.kind == "cec":
            self.notes = _configure_cec(
                self.engine,
                self.config,
                self.spec["profile"],
                self.job["seed"],
                self.job["base_budget"],
                self.draw_score,
                self.spec["options"],
            )
        else:
            for name, value in self.spec["options"].items():
                self.engine.set_option(name, value)
            self.engine.new_game()
            self.engine.is_ready()

    def _timeout(self, node_bound):
        cfg = self.config.engine
        if "move_timeout_s" in self.spec:
            return self.spec["move_timeout_s"]
        base = float(cfg.get("watchdog_base_s", 30.0))
        min_nps = max(1, int(cfg.get("watchdog_min_nps", 20000)))
        return base + node_bound / min_nps

    def think(self, fen, moves, clocks):
        """Asks for a move. `clocks` maps side -> (remaining, increment) of
        the node-clock players (None for the others)."""
        self.engine.set_position(fen, moves)
        if self.clock == CLOCK_NODE:
            own = clocks[self.side]
            opp = clocks[other(self.side)] or own
            white, black = (own, opp) if self.side == WHITE else (opp, own)
            args = f"wtime {white[0]} btime {black[0]} winc {white[1]} binc {black[1]}"
            # The engine may spend at most remaining/15 + increment, plus the
            # free opening-book search of 8 x B.
            bound = own[0] // 15 + own[1] + 8 * self.job["base_budget"]
        elif self.clock == CLOCK_FIXED:
            args = f"nodes {self.spec['nodes_per_move']}"
            bound = self.spec["nodes_per_move"]
        else:
            args = self.spec["go"]
            bound = 0
        return self.engine.go(args, timeout=self._timeout(bound))

    def close(self):
        if self.engine is not None:
            self.engine.close()


# The engine set-up of one side, also used by the spectator's challenge
# (docs/m5-spectator.md 3, 10.7): the same profile, budget and start.
PlayerEngine = _Player


class _Referee:
    """The referee process: rules authority and evaluator."""

    def __init__(self, job, config, profile):
        self.job = job
        self.config = config
        self.profile = profile
        self.hash = profiles.profile_hash(profile)
        self.fen = job["opening"]["fen"]
        self.first_side = self.fen.split()[1]
        self.engine = None
        self.calls = 0
        self.nodes_total = 0
        self.ply = 0

    def start(self):
        cfg = self.config.engine
        self.engine = UciEngine(
            [self.config.engine_path],
            name="referee",
            startup_timeout=float(cfg.get("startup_timeout_s", 20.0)),
            command_timeout=float(cfg.get("command_timeout_s", 20.0)),
        )
        try:
            self.engine.start()
            _configure_cec(self.engine, self.config, self.profile, 0, self.job["base_budget"], 0, {})
        except EngineFailure as exc:
            raise _RefereeFailure(exc.kind, f"{exc.message}; {exc.detail}", 0) from exc

    def side_to_move(self, n_moves):
        if n_moves % 2 == 0:
            return self.first_side
        return other(self.first_side)

    def _guard(self, call, *args):
        try:
            return call(*args)
        except EngineFailure as exc:
            raise _RefereeFailure(exc.kind, f"{exc.message}; {exc.detail}", self.ply) from exc

    def sync(self, moves):
        """Sets the position and returns its status."""
        self.ply = len(moves)
        self._guard(self.engine.set_position, self.fen, moves)
        return self._guard(self.engine.status)

    def legal(self):
        return self._guard(self.engine.legal)

    def current_fen(self):
        return self._guard(self.engine.fen)

    def san(self):
        return self._guard(self.engine.san)

    def evaluate(self, moves, nodes):
        """Searches the position after `moves` with `nodes` nodes. All
        tables are cleared first, so the answer depends only on the
        position (with its history) and the node count. Scores are
        converted to White's point of view."""
        self.ply = len(moves)
        cfg = self.config.engine
        timeout = float(cfg.get("watchdog_base_s", 30.0)) + nodes / max(
            1, int(cfg.get("watchdog_min_nps", 20000))
        )
        self._guard(self.engine.new_game)
        self._guard(self.engine.set_position, self.fen, moves)
        outcome = self._guard(self.engine.go, f"nodes {nodes}", timeout)
        cp = outcome.cp
        if cp is None or outcome.nodes is None:
            raise _RefereeFailure("protocol", "referee search without score or nodes", self.ply)
        sign = sign_of(self.side_to_move(len(moves)))
        self.calls += 1
        self.nodes_total += outcome.nodes
        mate = outcome.mate
        return {
            "cp": sign * cp,
            "mate": None if mate is None else sign * mate,
            "depth": outcome.depth,
            "nodes": outcome.nodes,
            "best": outcome.bestmove,
            "pv": " ".join(outcome.pv),
        }

    def close(self):
        if self.engine is not None:
            self.engine.close()


def search_lines(outcome, sign):
    """The info lines of a search with White's-view scores (mates mapped as
    in `score_cp`); the last one is the line the move was decided by."""
    out = []
    for depth, kind, value, nodes, pv in outcome.lines:
        cp = score_to_cp(kind, value)
        out.append(
            {
                "depth": depth,
                "score_cp": None if cp is None else sign * cp,
                "score_mate": sign * value if kind == "mate" and value is not None else None,
                "nodes": nodes,
                "pv": " ".join(pv),
            }
        )
    return out


def terminal_value(status, mover):
    """Referee value (White's view) of a finished position reached by a
    move of `mover`: (cp, mate)."""
    if status == "checkmate":
        return sign_of(mover) * MATE_CP, 0
    return 0, None


# -- one attempt --------------------------------------------------------------


class _Attempt:
    def __init__(self, job, config, attempt, on_move=None):
        self.job = job
        self.config = config
        self.attempt = attempt
        self.on_move = on_move
        self.players = {
            WHITE: _Player(WHITE, job["white"], job, config),
            BLACK: _Player(BLACK, job["black"], job, config),
        }
        base_referee = job["referee_profile"] or _base_referee_profile(config)
        referee_profile = profiles.referee_profile_for(
            base_referee,
            [p.spec.get("profile") for p in self.players.values() if p.kind == "cec"],
        )
        self.referee = _Referee(job, config, referee_profile)
        averages = [p.budget["average"] for p in self.players.values() if p.budget is not None]
        self.referee_nodes = int(
            job["referee_nodes"]
            or budget_mod.referee_budget(config, job["base_budget"], averages)
        )
        self.recheck_nodes = budget_mod.recheck_budget(config, self.referee_nodes)
        self.mode = job["referee_mode"]
        self.settings = AdjudicationSettings(job["adjudication"])
        self.event_settings = EventSettings(config.events)
        self.moves = list(job["prefix_moves"])
        # Plies of the game before the opening position (see the module
        # documentation); adjudication counts game plies.
        self.ply_offset = int(job["opening"].get("plies") or 0)
        self.records = []
        self.events = []
        self.errors = []
        self.adjudication_log = []
        self.evals = {}
        self.start_fen = None
        self.start_ref = None
        self.final_status = None
        self.final_mover = None

    # -- engine lifecycle ------------------------------------------------------

    def _start_engines(self):
        for side in SIDES:
            try:
                self.players[side].start()
            except EngineFailure as exc:
                raise _PlayerFailure(side, exc.kind, f"{exc.message}; {exc.detail}", 0) from exc
        self.referee.start()

    def close(self):
        for side in SIDES:
            try:
                self.players[side].close()
            except Exception:  # noqa: BLE001 - closing must never raise
                pass
        try:
            self.referee.close()
        except Exception:  # noqa: BLE001
            pass

    def run(self):
        try:
            self._start_engines()
            return self._play()
        finally:
            self.close()

    # -- helpers ---------------------------------------------------------------

    def _clocks(self):
        return {
            side: (p.remaining, p.inc) if p.clock == CLOCK_NODE else None
            for side, p in self.players.items()
        }

    def _evaluate(self, n_moves, nodes):
        """Referee evaluation of the position after the first `n_moves`
        moves, cached per (position, budget)."""
        key = (n_moves, nodes)
        if key not in self.evals:
            if (
                n_moves == len(self.moves)
                and self.final_status is not None
                and self.final_status != "ongoing"
            ):
                cp, mate = terminal_value(self.final_status, self.final_mover)
                self.evals[key] = {"cp": cp, "mate": mate, "depth": 0, "nodes": 0, "best": None, "pv": ""}
            else:
                self.evals[key] = self.referee.evaluate(self.moves[:n_moves], nodes)
        return self.evals[key]

    def _recheck_move(self, ply):
        """Re-check scores (White's view) before and after move `ply`."""
        before = self._evaluate(ply - 1, self.recheck_nodes)
        after = self._evaluate(ply, self.recheck_nodes)
        return before["cp"], after["cp"]

    # -- the game --------------------------------------------------------------

    def _play(self):
        job = self.job
        fen0 = job["opening"]["fen"]
        referee = self.referee
        clamp_cp = self.event_settings.accuracy_clamp_cp
        every_move = self.mode == "every_move"
        on_demand = self.mode == "on_demand"
        adjudicator = Adjudicator(self.settings)
        own = {WHITE: None, BLACK: None}

        status = referee.sync(self.moves)
        if status != "ongoing":
            # Nothing to play: the opening itself is a finished position.
            return self._finish_by_status(status, other(referee.side_to_move(len(self.moves))))
        legal = referee.legal()
        self.start_fen = referee.current_fen()
        prev_eval = None
        detector = None
        if every_move:
            prev_eval = self._evaluate(len(self.moves), self.referee_nodes)
            self.start_ref = prev_eval
            if job["detect_events"]:
                detector = EventDetector(
                    self.event_settings,
                    prev_eval["cp"],
                    self.start_fen,
                    recheck=self._recheck_move,
                    start_ply=len(self.moves),
                )

        offset = self.ply_offset
        while True:
            if offset + len(self.moves) >= self.settings.max_plies:
                return self._finish(None, "move_cap")
            side = referee.side_to_move(len(self.moves))
            player = self.players[side]
            ply = len(self.moves) + 1
            try:
                outcome = player.think(fen0, self.moves, self._clocks())
            except EngineFailure as exc:
                raise _PlayerFailure(side, exc.kind, f"{exc.message}; {exc.detail}", ply) from exc

            nodes = outcome.nodes
            remaining_before = player.remaining
            if player.clock == CLOCK_NODE:
                if nodes is None or nodes < 0:
                    raise _PlayerFailure(side, "protocol", "no node count before bestmove", ply)
                if nodes > player.remaining:
                    self.errors.append(
                        self._error(
                            ply,
                            side,
                            "budget",
                            f"reported {nodes} nodes with {player.remaining} remaining",
                        )
                    )
                    return self._finish(other(side), "budget")
            for note in outcome.notes:
                if note.lower().startswith(INTERNAL_ERROR_PREFIX):
                    # The engine caught a bug of its own and answered all
                    # the same: an engine error, but the game goes on.
                    self.errors.append(self._error(ply, side, INTERNAL_ERROR, note[:300]))
            move = outcome.bestmove
            if move not in legal:
                self.errors.append(self._error(ply, side, "illegal_move", f"bestmove {move}"))
                return self._finish(other(side), "illegal_move")
            if player.clock == CLOCK_NODE:
                player.remaining = player.remaining - nodes + player.inc
            if nodes is not None:
                player.nodes_used += nodes

            self.moves.append(move)
            sign = sign_of(side)
            own_cp = outcome.cp
            if own_cp is not None:
                own[side] = sign * own_cp
            status = referee.sync(self.moves)
            fen = referee.current_fen()
            realnodes = outcome.strings.get("realnodes")
            record = {
                "ply": ply,
                "side": side,
                "move": move,
                "san": None,
                "fen": fen,
                "white_cp": own[WHITE],
                "black_cp": own[BLACK],
                "score_cp": None if own_cp is None else sign * own_cp,
                "score_mate": None if outcome.mate is None else sign * outcome.mate,
                "depth": outcome.depth,
                "nodes": nodes,
                "pv": " ".join(outcome.pv),
                "remaining_before": remaining_before,
                "remaining": player.remaining,
                "book": 1 if outcome.strings.get("book") == "1" else 0,
                "realnodes": int(realnodes) if realnodes and realnodes.isdigit() else None,
                "ref_cp": None,
                "ref_mate": None,
                "ref_depth": None,
                "ref_nodes": None,
                "ref_best": None,
                "ref_pv": None,
                "loss_cp": None,
                "extras": dict(outcome.strings),
            }
            if job["record_lines"]:
                record["lines"] = search_lines(outcome, sign)
            self.records.append(record)

            if status != "ongoing":
                self.final_status = status
                self.final_mover = side
                if every_move:
                    self._attach_eval(record, self._evaluate(len(self.moves), self.referee_nodes))
                    record["loss_cp"] = accuracy_loss(prev_eval["cp"], record["ref_cp"], side, clamp_cp)
                    if detector is not None:
                        self.events.extend(detector.on_move(side, record["ref_cp"], fen))
                self._emit(record)
                return self._finish_by_status(status, side)

            legal = referee.legal()
            current = None
            game_ply = offset + len(self.moves)
            if every_move or (on_demand and adjudicator.needs_referee(game_ply, own)):
                current = self._evaluate(len(self.moves), self.referee_nodes)
                self._attach_eval(record, current)
                if prev_eval is not None:
                    record["loss_cp"] = accuracy_loss(prev_eval["cp"], current["cp"], side, clamp_cp)

            verdict = None
            candidate = adjudicator.update(
                game_ply, None if current is None else current["cp"], own
            )
            if candidate is not None:
                recheck = self._evaluate(len(self.moves), self.recheck_nodes)
                confirmed = adjudicator.resolve(candidate, recheck["cp"])
                self.adjudication_log.append(
                    {
                        "ply": len(self.moves),
                        "game_ply": game_ply,
                        "kind": candidate.kind,
                        "winner": candidate.winner,
                        "referee_cp": current["cp"],
                        "recheck_cp": recheck["cp"],
                        "confirmed": confirmed,
                    }
                )
                if confirmed:
                    verdict = candidate

            if detector is not None:
                self.events.extend(detector.on_move(side, record["ref_cp"], fen))
            self._emit(record)
            if verdict is not None:
                if verdict.kind == "resign":
                    return self._finish(verdict.winner, "adjudication_resign")
                return self._finish(None, "adjudication_draw")
            prev_eval = current

    @staticmethod
    def _attach_eval(record, evaluation):
        record["ref_cp"] = evaluation["cp"]
        record["ref_mate"] = evaluation["mate"]
        record["ref_depth"] = evaluation["depth"]
        record["ref_nodes"] = evaluation["nodes"]
        record["ref_best"] = evaluation["best"]
        record["ref_pv"] = evaluation["pv"]

    def _emit(self, record):
        if self.on_move is not None:
            self.on_move(record)

    def _error(self, ply, side, kind, detail):
        return {"attempt": self.attempt, "ply": ply, "side": side, "kind": kind, "detail": detail}

    # -- results ---------------------------------------------------------------

    def _finish_by_status(self, status, mover):
        if status == "checkmate":
            return self._finish(mover, "checkmate")
        return self._finish(None, status)

    def _finish(self, winner, termination):
        """Builds the result. `winner` is WHITE, BLACK or None (draw)."""
        job = self.job
        drawn = winner is None
        if drawn and job["armageddon"]:
            # Armageddon: Black wins a drawn game.
            winner = BLACK
        if winner == WHITE:
            result = RESULT_WHITE
        elif winner == BLACK:
            result = RESULT_BLACK
        else:
            result = RESULT_DRAW

        san = None
        if termination not in ("no_response", "crash", "protocol"):
            try:
                self.referee.sync(self.moves)
                san = self.referee.san()
            except _RefereeFailure:
                san = None
        if san is not None:
            offset = len(job["prefix_moves"])
            for index, record in enumerate(self.records):
                if offset + index < len(san):
                    record["san"] = san[offset + index]

        white = self.players[WHITE]
        black = self.players[BLACK]
        return {
            "job_id": job["job_id"],
            "meta": job["meta"],
            "white_name": white.name,
            "black_name": black.name,
            "white_hash": white.hash,
            "black_hash": black.hash,
            "white_identity": white.identity,
            "black_identity": black.identity,
            "white_kind": white.kind,
            "black_kind": black.kind,
            "opening_fen": job["opening"]["fen"],
            "opening_id": job["opening"]["id"],
            "opening_plies": self.ply_offset,
            "prefix_moves": list(job["prefix_moves"]),
            "seed": job["seed"],
            "base_budget": job["base_budget"],
            "tournament_permille": job["tournament_permille"],
            "budgets": {
                "white": white.describe_budget(),
                "black": black.describe_budget(),
                "referee_nodes": self.referee_nodes,
                "recheck_nodes": self.recheck_nodes,
            },
            "adjudication": self.settings.as_dict(),
            "event_settings": self.event_settings.as_dict(),
            "referee_mode": self.mode,
            "referee_hash": self.referee.hash,
            "referee_profile": self.referee.profile,
            "armageddon": job["armageddon"],
            "result": result,
            "winner": winner,
            "drawn_on_board": drawn,
            "termination": termination,
            "plies": len(self.moves),
            "start_fen": self.start_fen,
            "start_ref_cp": None if self.start_ref is None else self.start_ref["cp"],
            "moves": self.records,
            "events": self.events,
            "errors": list(self.errors),
            "adjudication_log": self.adjudication_log,
            "notes": {"white": white.notes, "black": black.notes},
            "white_nodes": white.nodes_used,
            "black_nodes": black.nodes_used,
            "referee_calls": self.referee.calls,
            "referee_nodes_total": self.referee.nodes_total,
        }

    def forfeit(self, failure):
        """Result after the second failure of a player: that player loses."""
        self.final_status = None
        return self._finish(other(failure.side), failure.kind)


# -- public entry points --------------------------------------------------------


def player_fingerprint(result):
    """Hash of everything the two players did: moves, own scores, depth,
    nodes, pv and budgets, ply by ply. Independent of the referee."""
    digest = hashlib.sha256()
    for m in result["moves"]:
        row = (
            m["ply"],
            m["side"],
            m["move"],
            m["score_cp"],
            m["score_mate"],
            m["depth"],
            m["nodes"],
            m["pv"],
            m["remaining"],
            m["book"],
            m["realnodes"],
        )
        digest.update(repr(row).encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def game_fingerprint(result):
    """Player fingerprint plus result and termination."""
    text = "|".join(
        [player_fingerprint(result), result["result"], result["termination"], str(result["plies"])]
    )
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def referee_fingerprint(result):
    """Hash of every referee number attached to the moves and of the events."""
    digest = hashlib.sha256()
    digest.update(repr(result.get("start_ref_cp")).encode("utf-8"))
    for m in result["moves"]:
        row = (m["ply"], m["ref_cp"], m["ref_mate"], m["ref_depth"], m["ref_nodes"], m["ref_best"], m["loss_cp"])
        digest.update(repr(row).encode("utf-8"))
    for e in result["events"]:
        digest.update(repr((e["ply"], e["kind"], e["side"], e["confirmed"])).encode("utf-8"))
    return digest.hexdigest()


def _cpu_seconds():
    """CPU time of this process and of its finished children (the engine
    processes of a game are waited for when the game ends)."""
    t = os.times()
    return t[0] + t[1] + t[2] + t[3]


def play_game(job, config, build=None, on_move=None):
    """Plays one game and returns its record (a JSON-serialisable dict).

    Raises `ConfigError` for an unusable job and `GameAborted` when the
    referee failed twice.
    """
    job = normalize_job(job, config)
    identity = job_hash(job, config)
    if build is None:
        build = engine_build_info(config.engine_path, config.root)
    failures = []
    started = time.time()
    clock = time.monotonic()
    cpu_before = _cpu_seconds()
    attempt = 0
    while True:
        attempt += 1
        runner = _Attempt(job, config, attempt, on_move)
        try:
            result = runner.run()
        except _PlayerFailure as failure:
            failures.append(
                {
                    "attempt": attempt,
                    "ply": failure.ply,
                    "side": failure.side,
                    "kind": failure.kind,
                    "detail": failure.detail,
                }
            )
            if attempt < MAX_ATTEMPTS:
                continue
            result = runner.forfeit(failure)
        except _RefereeFailure as failure:
            failures.append(
                {
                    "attempt": attempt,
                    "ply": failure.ply,
                    "side": "referee",
                    "kind": failure.kind,
                    "detail": failure.detail,
                }
            )
            if attempt < MAX_ATTEMPTS:
                continue
            raise GameAborted(f"{job['job_id']}: referee failed twice: {failure}") from failure
        break
    result["errors"] = failures + result["errors"]
    result["attempts"] = attempt
    result["job_hash"] = identity
    result["engine_build"] = build
    result["started_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started))
    result["wall_ms"] = int((time.monotonic() - clock) * 1000)
    cpu = _cpu_seconds() - cpu_before
    # Windows does not report the CPU time of child processes.
    result["cpu_ms"] = int(cpu * 1000) if os.name != "nt" else None
    result["fingerprint"] = game_fingerprint(result)
    result["player_fingerprint"] = player_fingerprint(result)
    result["referee_fingerprint"] = referee_fingerprint(result)
    return result
