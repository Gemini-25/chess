"""SQLite storage: one file, one writer (WAL mode).

The process that owns a `Store` is the only writer; worker processes hand
their finished games back to it. Readers may open the same file at any time
(`Store(path, readonly=True)`).

Tables (documented in docs/db-schema.md): meta, runs, profiles, openings,
games, moves, events, errors, failures; from schema version 3 also
move_lines (intermediate info lines), the exhibition league (ex_*), the
broadcast state (bc_*), the commentary (derived_events, commentary) and the
challenge games (ch_games).

Version 3 only adds tables. A version 2 file is opened as it is (and stays
version 2: `save_game` then keeps no info lines) unless it is opened with
`upgrade=True`, which adds the new tables and raises the version in one
transaction. Only the spectator (`watch`) opens files that way. A new file
is created at the current version.

A run is tied to the configuration it was created with (`runs.config_hash`)
and every game to the exact job it was played from (`games.job_hash`), so
that games played under different settings are never taken for one another.
"""

import json
import os
import pathlib
import sqlite3
import time

from .config import ConfigError

# Version 2 (2026-11-29): runs.config_hash, games.job_hash and
# games.opening_plies were added.
# Version 3 (2026-12): tables only (SCHEMA_V3); version 2 files are raised
# to 3 on request (`Store(path, upgrade=True)`).
SCHEMA_VERSION = 3
# The oldest version this program opens without changing it.
OLDEST_VERSION = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL UNIQUE,
    purpose       TEXT,
    run_seed      TEXT,
    base_budget   INTEGER,
    config_json   TEXT NOT NULL,
    config_hash   TEXT,
    engine_build  TEXT,
    engine_binary TEXT,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS profiles (
    hash   TEXT PRIMARY KEY,
    name   TEXT,
    kind   TEXT NOT NULL,
    family TEXT,
    json   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS openings (
    id       INTEGER PRIMARY KEY,
    set_name TEXT NOT NULL,
    idx      INTEGER NOT NULL,
    fen      TEXT NOT NULL,
    moves    TEXT,
    plies    INTEGER,
    ref_cp   INTEGER,
    UNIQUE (set_name, idx),
    UNIQUE (set_name, fen)
);

CREATE TABLE IF NOT EXISTS games (
    id                  INTEGER PRIMARY KEY,
    run_id              INTEGER NOT NULL REFERENCES runs(id),
    job_id              TEXT NOT NULL,
    white_hash          TEXT NOT NULL REFERENCES profiles(hash),
    black_hash          TEXT NOT NULL REFERENCES profiles(hash),
    white_name          TEXT,
    black_name          TEXT,
    job_hash            TEXT,
    opening_fen         TEXT NOT NULL,
    opening_id          TEXT,
    opening_plies       INTEGER NOT NULL DEFAULT 0,
    prefix_moves        TEXT,
    seed                INTEGER NOT NULL,
    base_budget         INTEGER NOT NULL,
    tournament_permille INTEGER NOT NULL,
    white_base          INTEGER,
    white_inc           INTEGER,
    black_base          INTEGER,
    black_inc           INTEGER,
    referee_nodes       INTEGER,
    budgets_json        TEXT NOT NULL,
    referee_mode        TEXT NOT NULL,
    referee_hash        TEXT,
    adjudication_json   TEXT NOT NULL,
    armageddon          INTEGER NOT NULL DEFAULT 0,
    result              TEXT NOT NULL,
    winner              TEXT,
    termination         TEXT NOT NULL,
    plies               INTEGER NOT NULL,
    start_fen           TEXT,
    start_ref_cp        INTEGER,
    attempts            INTEGER NOT NULL DEFAULT 1,
    engine_build        TEXT,
    engine_dirty        INTEGER,
    engine_binary       TEXT,
    white_nodes         INTEGER,
    black_nodes         INTEGER,
    referee_calls       INTEGER,
    referee_nodes_total INTEGER,
    fingerprint         TEXT,
    player_fingerprint  TEXT,
    referee_fingerprint TEXT,
    meta_json           TEXT,
    adjudication_log    TEXT,
    started_at          TEXT,
    wall_ms             INTEGER,
    cpu_ms              INTEGER,
    UNIQUE (run_id, job_id)
);

CREATE TABLE IF NOT EXISTS moves (
    game_id    INTEGER NOT NULL REFERENCES games(id),
    ply        INTEGER NOT NULL,
    side       TEXT NOT NULL,
    move       TEXT NOT NULL,
    san        TEXT,
    fen        TEXT,
    white_cp   INTEGER,
    black_cp   INTEGER,
    score_cp   INTEGER,
    score_mate INTEGER,
    depth      INTEGER,
    nodes      INTEGER,
    pv         TEXT,
    remaining  INTEGER,
    book       INTEGER NOT NULL DEFAULT 0,
    realnodes  INTEGER,
    ref_cp     INTEGER,
    ref_mate   INTEGER,
    ref_depth  INTEGER,
    ref_nodes  INTEGER,
    ref_best   TEXT,
    ref_pv     TEXT,
    loss_cp    INTEGER,
    extras     TEXT,
    PRIMARY KEY (game_id, ply)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS events (
    id        INTEGER PRIMARY KEY,
    game_id   INTEGER NOT NULL REFERENCES games(id),
    ply       INTEGER NOT NULL,
    kind      TEXT NOT NULL,
    side      TEXT,
    confirmed INTEGER NOT NULL,
    data_json TEXT
);

CREATE TABLE IF NOT EXISTS errors (
    id      INTEGER PRIMARY KEY,
    game_id INTEGER NOT NULL REFERENCES games(id),
    attempt INTEGER,
    ply     INTEGER,
    side    TEXT,
    kind    TEXT NOT NULL,
    detail  TEXT
);

CREATE TABLE IF NOT EXISTS failures (
    id         INTEGER PRIMARY KEY,
    run_id     INTEGER NOT NULL REFERENCES runs(id),
    job_id     TEXT NOT NULL,
    kind       TEXT NOT NULL,
    detail     TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS games_run ON games(run_id);
CREATE INDEX IF NOT EXISTS events_game ON events(game_id);
CREATE INDEX IF NOT EXISTS errors_game ON errors(game_id);
"""

# Tables added by schema version 3 (docs/m5-spectator.md section 13).
SCHEMA_V3 = """
CREATE TABLE IF NOT EXISTS move_lines (
    game_id    INTEGER NOT NULL REFERENCES games(id),
    ply        INTEGER NOT NULL,
    seq        INTEGER NOT NULL,
    depth      INTEGER,
    score_cp   INTEGER,
    score_mate INTEGER,
    nodes      INTEGER,
    pv         TEXT,
    PRIMARY KEY (game_id, ply, seq)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS ex_leagues (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL UNIQUE,
    run_id        INTEGER NOT NULL REFERENCES runs(id),
    seed          INTEGER NOT NULL,
    definition    TEXT NOT NULL,
    engine_binary TEXT NOT NULL,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ex_players (
    league_id    INTEGER NOT NULL REFERENCES ex_leagues(id),
    key          TEXT NOT NULL,
    name         TEXT NOT NULL,
    division     INTEGER NOT NULL,
    seat         INTEGER NOT NULL,
    profile_hash TEXT NOT NULL REFERENCES profiles(hash),
    initial_elo  INTEGER NOT NULL DEFAULT 1500,
    PRIMARY KEY (league_id, key)
);

CREATE TABLE IF NOT EXISTS ex_matches (
    league_id   INTEGER NOT NULL REFERENCES ex_leagues(id),
    round       INTEGER NOT NULL,
    division    INTEGER NOT NULL,
    board       INTEGER NOT NULL,
    first_white TEXT NOT NULL,
    first_black TEXT NOT NULL,
    opening_id  TEXT NOT NULL,
    opening_fen TEXT NOT NULL,
    PRIMARY KEY (league_id, round, division, board)
);

CREATE TABLE IF NOT EXISTS bc_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bc_state (
    source     TEXT PRIMARY KEY,
    mode       TEXT NOT NULL,
    paused     INTEGER NOT NULL,
    started    INTEGER NOT NULL,
    round      INTEGER NOT NULL,
    phase      TEXT NOT NULL,
    phase_ms   INTEGER NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bc_games (
    source      TEXT NOT NULL,
    job_id      TEXT NOT NULL,
    round       INTEGER NOT NULL,
    phase       TEXT NOT NULL,
    phase_ms    INTEGER NOT NULL,
    visible_ply INTEGER NOT NULL,
    game_id     INTEGER REFERENCES games(id),
    done_seq    INTEGER,
    PRIMARY KEY (source, job_id)
);

CREATE TABLE IF NOT EXISTS bc_log (
    id      INTEGER PRIMARY KEY,
    at      TEXT NOT NULL,
    source  TEXT,
    action  TEXT NOT NULL,
    client  TEXT,
    allowed INTEGER NOT NULL,
    detail  TEXT
);

CREATE TABLE IF NOT EXISTS derived_events (
    game_id   INTEGER NOT NULL REFERENCES games(id),
    seq       INTEGER NOT NULL,
    ply       INTEGER NOT NULL,
    at_ply    INTEGER NOT NULL,
    after_end INTEGER NOT NULL DEFAULT 0,
    kind      TEXT NOT NULL,
    side      TEXT,
    data_json TEXT,
    PRIMARY KEY (game_id, seq)
);

CREATE TABLE IF NOT EXISTS commentary (
    game_id   INTEGER NOT NULL REFERENCES games(id),
    seq       INTEGER NOT NULL,
    ply       INTEGER NOT NULL,
    at_ply    INTEGER NOT NULL,
    after_end INTEGER NOT NULL DEFAULT 0,
    kind      TEXT NOT NULL,
    side      TEXT,
    template  TEXT NOT NULL,
    text      TEXT NOT NULL,
    data_json TEXT,
    PRIMARY KEY (game_id, seq)
);

CREATE TABLE IF NOT EXISTS ch_games (
    id          INTEGER PRIMARY KEY,
    source      TEXT NOT NULL,
    player_key  TEXT NOT NULL,
    user_color  TEXT NOT NULL,
    budget_json TEXT NOT NULL,
    seed        INTEGER NOT NULL,
    moves       TEXT NOT NULL DEFAULT '',
    result      TEXT,
    termination TEXT,
    created_at  TEXT NOT NULL,
    ended_at    TEXT
);
"""

LINE_COLUMNS = ("depth", "score_cp", "score_mate", "nodes", "pv")

MOVE_COLUMNS = (
    "ply",
    "side",
    "move",
    "san",
    "fen",
    "white_cp",
    "black_cp",
    "score_cp",
    "score_mate",
    "depth",
    "nodes",
    "pv",
    "remaining",
    "book",
    "realnodes",
    "ref_cp",
    "ref_mate",
    "ref_depth",
    "ref_nodes",
    "ref_best",
    "ref_pv",
    "loss_cp",
)


def _json(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class StoreError(ConfigError):
    """The database cannot be used as asked."""


class RunMismatch(StoreError):
    """An existing run was asked for with settings it was not created with."""


class Store:
    """The league database. Use one instance per process."""

    def __init__(self, path, readonly=False, upgrade=False):
        self.path = path
        self.readonly = readonly
        if readonly:
            if not os.path.exists(path):
                raise StoreError(f"database {path} does not exist")
            uri = pathlib.Path(path).resolve().as_uri() + "?mode=ro"
            self.db = sqlite3.connect(uri, uri=True, timeout=30.0)
            self.version = self._read_version()
        else:
            folder = os.path.dirname(os.path.abspath(path))
            os.makedirs(folder, exist_ok=True)
            self.db = sqlite3.connect(path, timeout=30.0)
            try:
                self._open_for_writing(upgrade)
            except BaseException:
                self.db.close()
                raise
        self.db.row_factory = sqlite3.Row

    def _read_version(self):
        try:
            row = self.db.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        except sqlite3.DatabaseError:
            return None
        return None if row is None else int(row[0])

    def _open_for_writing(self, upgrade):
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        version = self._read_version()
        if version is None:
            # A new file: every table of the current version.
            with self.db:
                self.db.executescript(SCHEMA + SCHEMA_V3)
                self.db.execute(
                    "INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', ?)",
                    (str(SCHEMA_VERSION),),
                )
            version = self._read_version()
        if version == SCHEMA_VERSION:
            self.db.executescript(SCHEMA + SCHEMA_V3)
        elif version == OLDEST_VERSION and upgrade:
            # Version 3 only adds tables: one transaction adds them and
            # raises the version, so a failure leaves a version 2 file.
            self.db.executescript(
                "BEGIN;\n"
                + SCHEMA_V3
                + f"\nUPDATE meta SET value = '{SCHEMA_VERSION}' WHERE key = 'schema_version';\nCOMMIT;"
            )
            version = self._read_version()
        elif version == OLDEST_VERSION:
            # Kept as it is: games are stored without their info lines.
            pass
        else:
            raise StoreError(
                f"{self.path} has schema version {version}, this program reads {OLDEST_VERSION} and "
                f"{SCHEMA_VERSION} (games stored by an older version of the runner cannot be mixed with "
                "new ones; a newer file needs a newer program; use a new file)"
            )
        self.version = version

    @property
    def has_v3(self):
        """The file has the tables of schema version 3."""
        return self.version is not None and self.version >= 3

    def close(self):
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    # -- runs ------------------------------------------------------------------

    def get_run(self, name):
        return self.db.execute("SELECT * FROM runs WHERE name = ?", (name,)).fetchone()

    def ensure_run(self, name, config, build=None, purpose=None, run_seed=None, base_budget=None):
        """Returns the id of run `name`, creating it with a snapshot of the
        configuration when it does not exist yet.

        A run belongs to one configuration: asking for an existing run with
        a configuration that plays games differently (another B, exchange
        rate, talent multiplier, adjudication rule, ...) raises
        `RunMismatch` instead of quietly mixing two kinds of games under
        one name.
        """
        row = self.get_run(name)
        if row is not None:
            stored = row["config_hash"]
            if stored is not None and stored != config.identity_hash():
                raise RunMismatch(
                    f"run {name!r} in {self.path} was created with another configuration "
                    f"(its base budget is {row['base_budget']}, now {config.base_budget}; other "
                    "settings may differ as well). Games played under different settings are "
                    "never mixed in one run: use another run name or another database"
                )
            return row["id"]
        with self.db:
            cursor = self.db.execute(
                "INSERT INTO runs (name, purpose, run_seed, base_budget, config_json, config_hash, "
                "engine_build, engine_binary, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    name,
                    purpose,
                    None if run_seed is None else str(run_seed),
                    base_budget if base_budget is not None else config.base_budget,
                    config.snapshot(),
                    config.identity_hash(),
                    None if build is None else build["label"],
                    None if build is None else build["binary_sha256"],
                    _now(),
                ),
            )
        return cursor.lastrowid

    def run_names(self):
        return [row["name"] for row in self.db.execute("SELECT name FROM runs ORDER BY id")]

    # -- profiles and openings ---------------------------------------------------

    def save_profile(self, digest, identity, kind="cec"):
        self.db.execute(
            "INSERT OR IGNORE INTO profiles (hash, name, kind, family, json) VALUES (?, ?, ?, ?, ?)",
            (digest, identity.get("name"), kind, identity.get("family"), _json(identity)),
        )

    def get_profile(self, digest):
        row = self.db.execute("SELECT json FROM profiles WHERE hash = ?", (digest,)).fetchone()
        return None if row is None else json.loads(row["json"])

    def save_openings(self, set_name, openings):
        """Stores an opening set (a list of dicts with fen, moves, plies,
        ref_cp); existing rows of the set are kept."""
        with self.db:
            for index, opening in enumerate(openings):
                self.db.execute(
                    "INSERT OR IGNORE INTO openings (set_name, idx, fen, moves, plies, ref_cp) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        set_name,
                        opening.get("id", index),
                        opening["fen"],
                        opening.get("moves"),
                        opening.get("plies"),
                        opening.get("ref_cp"),
                    ),
                )

    def load_openings(self, set_name):
        rows = self.db.execute(
            "SELECT idx, fen, moves, plies, ref_cp FROM openings WHERE set_name = ? ORDER BY idx",
            (set_name,),
        )
        return [
            {"id": r["idx"], "fen": r["fen"], "moves": r["moves"], "plies": r["plies"], "ref_cp": r["ref_cp"]}
            for r in rows
        ]

    # -- games -----------------------------------------------------------------

    def finished_job_ids(self, run_id):
        rows = self.db.execute("SELECT job_id FROM games WHERE run_id = ?", (run_id,))
        return {row["job_id"] for row in rows}

    def finished_job_hashes(self, run_id):
        """{job id: job hash} of the stored games of a run (see
        `game.job_hash`)."""
        rows = self.db.execute("SELECT job_id, job_hash FROM games WHERE run_id = ?", (run_id,))
        return {row["job_id"]: row["job_hash"] for row in rows}

    def run_binaries(self, run_id):
        """Distinct engine binaries (SHA-256) of the games of a run."""
        rows = self.db.execute(
            "SELECT DISTINCT engine_binary FROM games WHERE run_id = ?", (run_id,)
        )
        return {row["engine_binary"] for row in rows}

    def save_game(self, run_id, result):
        """Stores one finished game with its moves, events and errors in a
        single transaction. Returns the game id."""
        budgets = result["budgets"]
        build = result.get("engine_build") or {}
        with self.db:
            self.save_profile(result["white_hash"], result["white_identity"], result["white_kind"])
            self.save_profile(result["black_hash"], result["black_identity"], result["black_kind"])
            if result.get("referee_profile") is not None:
                self.save_profile(result["referee_hash"], result["referee_profile"], "referee")
            cursor = self.db.execute(
                "INSERT INTO games (run_id, job_id, job_hash, white_hash, black_hash, white_name, "
                "black_name, opening_fen, opening_id, opening_plies, prefix_moves, seed, base_budget, "
                "tournament_permille, "
                "white_base, white_inc, black_base, black_inc, referee_nodes, budgets_json, "
                "referee_mode, referee_hash, adjudication_json, armageddon, result, winner, "
                "termination, plies, start_fen, start_ref_cp, attempts, engine_build, engine_dirty, "
                "engine_binary, white_nodes, black_nodes, referee_calls, referee_nodes_total, "
                "fingerprint, player_fingerprint, referee_fingerprint, meta_json, adjudication_log, "
                "started_at, wall_ms, cpu_ms) VALUES (" + ", ".join(["?"] * 46) + ")",
                (
                    run_id,
                    result["job_id"],
                    result.get("job_hash"),
                    result["white_hash"],
                    result["black_hash"],
                    result["white_name"],
                    result["black_name"],
                    result["opening_fen"],
                    None if result.get("opening_id") is None else str(result["opening_id"]),
                    int(result.get("opening_plies") or 0),
                    " ".join(result.get("prefix_moves") or []),
                    result["seed"],
                    result["base_budget"],
                    result["tournament_permille"],
                    budgets["white"].get("base"),
                    budgets["white"].get("inc"),
                    budgets["black"].get("base"),
                    budgets["black"].get("inc"),
                    budgets.get("referee_nodes"),
                    _json(budgets),
                    result["referee_mode"],
                    result.get("referee_hash"),
                    _json(result["adjudication"]),
                    1 if result.get("armageddon") else 0,
                    result["result"],
                    result.get("winner"),
                    result["termination"],
                    result["plies"],
                    result.get("start_fen"),
                    result.get("start_ref_cp"),
                    result.get("attempts", 1),
                    build.get("label"),
                    None if "dirty" not in build else (1 if build["dirty"] else 0),
                    build.get("binary_sha256"),
                    result.get("white_nodes"),
                    result.get("black_nodes"),
                    result.get("referee_calls"),
                    result.get("referee_nodes_total"),
                    result.get("fingerprint"),
                    result.get("player_fingerprint"),
                    result.get("referee_fingerprint"),
                    _json(result.get("meta") or {}),
                    _json(result.get("adjudication_log") or []),
                    result.get("started_at"),
                    result.get("wall_ms"),
                    result.get("cpu_ms"),
                ),
            )
            game_id = cursor.lastrowid
            columns = ", ".join(MOVE_COLUMNS)
            marks = ", ".join(["?"] * (len(MOVE_COLUMNS) + 2))
            self.db.executemany(
                f"INSERT INTO moves (game_id, {columns}, extras) VALUES ({marks})",
                [
                    tuple([game_id] + [m.get(col) for col in MOVE_COLUMNS] + [_json(m.get("extras") or {})])
                    for m in result["moves"]
                ],
            )
            self.db.executemany(
                "INSERT INTO events (game_id, ply, kind, side, confirmed, data_json) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (game_id, e["ply"], e["kind"], e.get("side"), 1 if e.get("confirmed") else 0, _json(e.get("data") or {}))
                    for e in result.get("events", [])
                ],
            )
            self.db.executemany(
                "INSERT INTO errors (game_id, attempt, ply, side, kind, detail) VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (game_id, e.get("attempt"), e.get("ply"), e.get("side"), e["kind"], e.get("detail"))
                    for e in result.get("errors", [])
                ],
            )
            if self.has_v3:
                # Intermediate info lines (jobs with record_lines); the last
                # line of a move is the line the move was decided by.
                rows = []
                for move in result["moves"]:
                    for seq, line in enumerate(move.get("lines") or []):
                        rows.append(
                            (game_id, move["ply"], seq) + tuple(line.get(col) for col in LINE_COLUMNS)
                        )
                self.db.executemany(
                    "INSERT INTO move_lines (game_id, ply, seq, depth, score_cp, score_mate, nodes, pv) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    rows,
                )
        return game_id

    def save_failure(self, run_id, job_id, kind, detail):
        """Records a job that could not be completed (it stays unfinished
        and is tried again on the next run)."""
        with self.db:
            self.db.execute(
                "INSERT INTO failures (run_id, job_id, kind, detail, created_at) VALUES (?, ?, ?, ?, ?)",
                (run_id, job_id, kind, detail, _now()),
            )

    # -- reading ---------------------------------------------------------------

    def games(self, run_id=None, where="", params=()):
        """Game rows as dicts (without moves), ordered by job id."""
        sql = "SELECT * FROM games"
        clauses = []
        args = []
        if run_id is not None:
            clauses.append("run_id = ?")
            args.append(run_id)
        if where:
            clauses.append(f"({where})")
            args.extend(params)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY job_id"
        return [dict(row) for row in self.db.execute(sql, args)]

    def game_by_job(self, run_id, job_id):
        row = self.db.execute(
            "SELECT * FROM games WHERE run_id = ? AND job_id = ?", (run_id, job_id)
        ).fetchone()
        return None if row is None else dict(row)

    def moves(self, game_id):
        rows = self.db.execute("SELECT * FROM moves WHERE game_id = ? ORDER BY ply", (game_id,))
        return [dict(row) for row in rows]

    def move_lines(self, game_id):
        """{ply: [line, ...]} of a game (empty without version 3 or lines)."""
        if not self.has_v3:
            return {}
        out = {}
        rows = self.db.execute(
            "SELECT ply, depth, score_cp, score_mate, nodes, pv FROM move_lines WHERE game_id = ? "
            "ORDER BY ply, seq",
            (game_id,),
        )
        for row in rows:
            out.setdefault(row["ply"], []).append({col: row[col] for col in LINE_COLUMNS})
        return out

    def events(self, game_id=None, run_id=None):
        if game_id is not None:
            rows = self.db.execute("SELECT * FROM events WHERE game_id = ? ORDER BY ply, id", (game_id,))
        elif run_id is not None:
            rows = self.db.execute(
                "SELECT e.* FROM events e JOIN games g ON g.id = e.game_id WHERE g.run_id = ? "
                "ORDER BY e.game_id, e.ply, e.id",
                (run_id,),
            )
        else:
            rows = self.db.execute("SELECT * FROM events ORDER BY game_id, ply, id")
        out = []
        for row in rows:
            item = dict(row)
            item["data"] = json.loads(item.pop("data_json") or "{}")
            item["confirmed"] = bool(item["confirmed"])
            out.append(item)
        return out

    def errors(self, game_id=None, run_id=None):
        if game_id is not None:
            rows = self.db.execute("SELECT * FROM errors WHERE game_id = ? ORDER BY id", (game_id,))
        elif run_id is not None:
            rows = self.db.execute(
                "SELECT e.*, g.job_id FROM errors e JOIN games g ON g.id = e.game_id "
                "WHERE g.run_id = ? ORDER BY e.id",
                (run_id,),
            )
        else:
            rows = self.db.execute("SELECT * FROM errors ORDER BY id")
        return [dict(row) for row in rows]

    def failures(self, run_id):
        rows = self.db.execute("SELECT * FROM failures WHERE run_id = ? ORDER BY id", (run_id,))
        return [dict(row) for row in rows]

    def load_game(self, game_id):
        """A stored game as a dict shaped like the runner's result."""
        row = self.db.execute("SELECT * FROM games WHERE id = ?", (game_id,)).fetchone()
        if row is None:
            return None
        game = dict(row)
        game["budgets"] = json.loads(game.pop("budgets_json"))
        game["adjudication"] = json.loads(game.pop("adjudication_json"))
        game["meta"] = json.loads(game.pop("meta_json") or "{}")
        game["adjudication_log"] = json.loads(game.get("adjudication_log") or "[]")
        game["prefix_moves"] = (game.get("prefix_moves") or "").split()
        game["armageddon"] = bool(game["armageddon"])
        moves = self.moves(game_id)
        lines = self.move_lines(game_id)
        for move in moves:
            move.pop("game_id", None)
            move["extras"] = json.loads(move.get("extras") or "{}")
            if move["ply"] in lines:
                move["lines"] = lines[move["ply"]]
        game["moves"] = moves
        game["events"] = [
            {"ply": e["ply"], "kind": e["kind"], "side": e["side"], "confirmed": e["confirmed"], "data": e["data"]}
            for e in self.events(game_id=game_id)
        ]
        game["errors"] = [
            {k: e[k] for k in ("attempt", "ply", "side", "kind", "detail")}
            for e in self.errors(game_id=game_id)
        ]
        return game
