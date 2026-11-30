"""The exhibition league: the spectator's temporary content source.

Made from the existing test players (profiles/test and profiles/m3/<family>)
so that the spectator can run before the tournament manager of milestone 4,
which replaces it through the same `RoundSource` contract (source.py).
docs/m5-spectator.md 5.2 - 5.5.

- Roster: config/exhibition.toml (two divisions of ten by default; `div1`
  keeps the first division, `quick` six players at B 2,000). The resolved
  definition, profiles included, is copied into the database when the league
  is created and only that copy is used afterwards.
- Pairings: double round robin per division (Berger circle; the second half
  repeats the first with the colours of game 1 swapped). A round holds one
  match per player of every division; a match is two games from the same
  opening with colours swapped. Seats are shuffled with the league seed.
- Openings: the opening set shuffled with the league seed, one per match,
  never twice in a league.
- Games: job id `s<season>/r<round>/d<division>/b<board>/g<game>`, seed
  derive_seed(seed, "exhibition-game", round, division, board, game), game
  number = order of (round, division, board, game).
- Standings: 1 / 0.5 / 0; ties by points, head-to-head points, wins,
  Sonneborn-Berger; still equal is shown as a tie (no playoff).
- Live Elo from 1500 with K = 20 in game-number order.
"""

import copy
import json
import os
import time
import tomllib

from . import budget as budget_mod
from . import game as game_mod
from . import openings as openings_mod
from . import profiles
from .config import REPO_ROOT, Config, ConfigError
from .seeds import DetRng, derive_seed
from .source import (
    Competition,
    Division,
    Fixture,
    GameSlot,
    LeagueTable,
    Match,
    NoMoreRounds,
    PlayerInfo,
    RatingBook,
    Round,
    RoundSource,
    SourceInfo,
    Stakes,
    Zone,
)

DEFINITION_PATH = os.path.join(REPO_ROOT, "config", "exhibition.toml")
VARIANTS = ("full", "div1", "quick")
ACTIVE_KEY = "active_source"
SOURCE_PREFIX = "exhibition:"
COMPETITION_KEY = "league"


def _json(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _merge(target, source):
    for key, value in source.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _merge(target[key], value)
        else:
            target[key] = copy.deepcopy(value)


# -- the definition ---------------------------------------------------------------


def load_definition_file(path=None):
    path = path or DEFINITION_PATH
    try:
        with open(path, "rb") as handle:
            return tomllib.load(handle)
    except OSError as exc:
        raise ConfigError(f"cannot read the exhibition league definition {path}: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid exhibition league definition {path}: {exc}") from exc


def _player_entry(raw, division, root):
    for field in ("key", "name", "profile"):
        if not isinstance(raw.get(field), str) or not raw[field]:
            raise ConfigError(f"exhibition player without a {field}: {raw!r}")
    path = raw["profile"]
    path = path if os.path.isabs(path) else os.path.join(root, path)
    profile = profiles.load_profile(path)
    if raw.get("override"):
        _merge(profile, raw["override"])
    profile = profiles.with_name(profile, raw["key"])
    profiles.validate_profile(profile)
    history = dict(raw.get("history") or {})
    if history and history.get("state", "normal") not in ("rising", "peak", "declining", "normal"):
        raise ConfigError(f"exhibition player {raw['key']}: unknown history state {history.get('state')!r}")
    return {
        "key": raw["key"],
        "name": raw["name"],
        "division": division,
        "profile": profile,
        "source_profile": raw["profile"],
        "history": history,
    }


def resolve_definition(raw, variant="full", root=REPO_ROOT, divisions=None):
    """The definition as a league uses it: plain JSON with the profiles in
    it. `variant`: "full", "div1" (first division only) or "quick"."""
    if variant not in VARIANTS:
        raise ConfigError(f"unknown exhibition variant {variant!r}")
    if divisions == 1 and variant == "full":
        variant = "div1"
    entries = {}
    divs = []
    for division in raw.get("divisions") or []:
        number = int(division["number"])
        players = [_player_entry(p, number, root) for p in division.get("players") or []]
        for player in players:
            if player["key"] in entries:
                raise ConfigError(f"exhibition player {player['key']} is listed twice")
            entries[player["key"]] = player
        divs.append(
            {
                "number": number,
                "name": str(division.get("name") or f"{number}부"),
                "zones": [dict(z) for z in division.get("zones") or []],
                "players": players,
            }
        )
    if not divs:
        raise ConfigError("the exhibition league definition has no divisions")
    out = {
        "name": str(raw.get("name") or "exhibition"),
        "label": str(raw.get("label") or "시범 리그"),
        "season": int(raw.get("season", 1)),
        "seed": int(raw.get("seed", 2026)),
        "elo_start": int(raw.get("elo_start", 1500)),
        "elo_k": int(raw.get("elo_k", 20)),
        "variant": variant,
        "base_budget": None,
    }
    if variant == "quick":
        quick = raw.get("quick") or {}
        keys = quick.get("players") or []
        missing = [key for key in keys if key not in entries]
        if missing:
            raise ConfigError(f"[quick] names unknown players: {', '.join(missing)}")
        players = []
        for key in keys:
            player = copy.deepcopy(entries[key])
            player["division"] = 1
            players.append(player)
        out["name"] = str(quick.get("name") or "quick")
        out["label"] = str(quick.get("label") or out["label"])
        out["base_budget"] = quick.get("base_budget")
        out["divisions"] = [
            {"number": 1, "name": "1부", "zones": [dict(z) for z in quick.get("zones") or []], "players": players}
        ]
    elif variant == "div1":
        first = copy.deepcopy(divs[0])
        first["zones"] = [z for z in first["zones"] if z.get("kind") == "champion"]
        out["divisions"] = [first]
    else:
        out["divisions"] = divs
    for division in out["divisions"]:
        if len(division["players"]) < 2:
            raise ConfigError(f"division {division['number']} needs at least two players")
    return out


def definition_digest(definition):
    return profiles.profile_hash(definition)


# -- pairings ---------------------------------------------------------------------


def berger_rounds(count):
    """Single round robin of `count` seats (0-based) by the circle method:
    a list of rounds, each a list of (white, black) seat pairs. With an odd
    count one seat rests every round (it is left out)."""
    seats = list(range(count))
    if count % 2:
        seats.append(None)
    n = len(seats)
    rounds = []
    order = list(seats)
    for r in range(n - 1):
        pairs = []
        for i in range(n // 2):
            a, b = order[i], order[n - 1 - i]
            # Alternate colours: the fixed seat by round, the others by table.
            if (i == 0 and r % 2 == 1) or (i > 0 and i % 2 == 1):
                a, b = b, a
            if a is not None and b is not None:
                pairs.append((a, b))
        rounds.append(pairs)
        order = [order[0]] + [order[-1]] + order[1:-1]
    return rounds


def double_round_robin(count):
    first = berger_rounds(count)
    second = [[(b, a) for a, b in pairs] for pairs in first]
    return first + second


def plan_league(definition, opening_set):
    """Seats and every match of the league (a pure function of the
    definition and the opening set)."""
    seed = definition["seed"]
    players = []
    matches = []
    for division in definition["divisions"]:
        number = division["number"]
        keys = [p["key"] for p in division["players"]]
        DetRng(derive_seed(seed, "exhibition-seats", number)).shuffle(keys)
        seat_of = {key: index for index, key in enumerate(keys)}
        for player in division["players"]:
            players.append(
                {
                    "key": player["key"],
                    "name": player["name"],
                    "division": number,
                    "seat": seat_of[player["key"]] + 1,
                    "profile": player["profile"],
                }
            )
        for round_index, pairs in enumerate(double_round_robin(len(keys)), start=1):
            for board, (a, b) in enumerate(pairs, start=1):
                matches.append(
                    {"round": round_index, "division": number, "board": board, "first_white": keys[a], "first_black": keys[b]}
                )
    matches.sort(key=lambda m: (m["round"], m["division"], m["board"]))
    order = list(range(len(opening_set)))
    DetRng(derive_seed(seed, "exhibition-openings")).shuffle(order)
    if len(matches) > len(order):
        raise ConfigError(
            f"the league needs {len(matches)} openings, the opening set has {len(order)}"
        )
    for match, index in zip(matches, order):
        opening = opening_set[index]
        match["opening_id"] = str(opening.get("id", index))
        match["opening_fen"] = opening["fen"]
    return players, matches


# -- creating and finding a league -------------------------------------------------


def league_config(current, snapshot_json, league_budget=None):
    """The configuration a league plays with: the game-shaping sections from
    the copy stored when the league was made (runs.config_json), everything
    else (engine path, [run], ...) from the current file. Returns (config,
    names of the sections where the file now differs). `league_budget`: the
    B the league was made with on purpose (--quick, --base-budget), which is
    not reported as a difference."""
    stored = json.loads(snapshot_json)
    data = copy.deepcopy(current.data)
    compare = copy.deepcopy(current.data)
    if league_budget is not None:
        compare["budget"]["base_budget"] = int(league_budget)
    changed = []
    for section in Config.IDENTITY_SECTIONS:
        if stored.get(section, {}) != compare.get(section, {}):
            changed.append(section)
        if section in stored:
            data[section] = copy.deepcopy(stored[section])
        else:
            data.pop(section, None)
    stored_hash = (stored.get("engine") or {}).get("hash_mb")
    if stored_hash != current.data["engine"].get("hash_mb"):
        changed.append("engine.hash_mb")
    data["engine"]["hash_mb"] = stored_hash
    return Config(data, root=current.root, path=current.path), changed


def run_name_for(definition, config, build):
    digest = profiles.profile_hash(
        {"definition": definition, "config": config.identity_hash(), "engine": build["binary_sha256"]}
    )
    return f"{definition['name']}-{digest[:8]}"


def _profile_row_hash(profile, config):
    """The hash the runner stores for this player (game.save_game)."""
    player = game_mod.normalize_player({"profile": profile}, config)
    return profiles.profile_hash(game_mod.player_identity(player))


def create_league(store, config, definition, build, opening_set):
    """Writes a new league (in the writer thread). Returns its name."""
    base = run_name_for(definition, config, build)
    name = base
    suffix = 1
    while store.db.execute("SELECT 1 FROM ex_leagues WHERE name = ?", (name,)).fetchone():
        suffix += 1
        name = f"{base}-{suffix}"
    players, matches = plan_league(definition, opening_set)
    run_id = store.ensure_run(name, config, build, purpose="exhibition", run_seed=definition["seed"])
    with store.db:
        for player in players:
            player_hash = _profile_row_hash(player["profile"], config)
            store.save_profile(player_hash, player["profile"], "cec")
            player["hash"] = player_hash
        cursor = store.db.execute(
            "INSERT INTO ex_leagues (name, run_id, seed, definition, engine_binary, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (name, run_id, definition["seed"], _json(definition), build["binary_sha256"], _now()),
        )
        league_id = cursor.lastrowid
        store.db.executemany(
            "INSERT INTO ex_players (league_id, key, name, division, seat, profile_hash, initial_elo) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (league_id, p["key"], p["name"], p["division"], p["seat"], p["hash"], definition["elo_start"])
                for p in players
            ],
        )
        store.db.executemany(
            "INSERT INTO ex_matches (league_id, round, division, board, first_white, first_black, opening_id, "
            "opening_fen) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (league_id, m["round"], m["division"], m["board"], m["first_white"], m["first_black"],
                 m["opening_id"], m["opening_fen"])
                for m in matches
            ],
        )
        store.db.execute(
            "INSERT OR REPLACE INTO bc_meta (key, value) VALUES (?, ?)", (ACTIVE_KEY, SOURCE_PREFIX + name)
        )
    return name


def active_league(store):
    """Name of the league bc_meta points at, or None."""
    row = store.db.execute("SELECT value FROM bc_meta WHERE key = ?", (ACTIVE_KEY,)).fetchone()
    if row is None or not str(row[0]).startswith(SOURCE_PREFIX):
        return None
    name = str(row[0])[len(SOURCE_PREFIX):]
    exists = store.db.execute("SELECT 1 FROM ex_leagues WHERE name = ?", (name,)).fetchone()
    return name if exists else None


def load_league(store, name):
    """Everything the source needs, read from the tables (writer thread)."""
    row = store.db.execute("SELECT * FROM ex_leagues WHERE name = ?", (name,)).fetchone()
    if row is None:
        raise ConfigError(f"no exhibition league {name!r}")
    run = store.db.execute("SELECT * FROM runs WHERE id = ?", (row["run_id"],)).fetchone()
    players = [
        dict(r) for r in store.db.execute(
            "SELECT key, name, division, seat, profile_hash, initial_elo FROM ex_players WHERE league_id = ? "
            "ORDER BY division, seat",
            (row["id"],),
        )
    ]
    for player in players:
        player["profile"] = store.get_profile(player["profile_hash"])
    matches = [
        dict(r) for r in store.db.execute(
            "SELECT round, division, board, first_white, first_black, opening_id, opening_fen FROM ex_matches "
            "WHERE league_id = ? ORDER BY round, division, board",
            (row["id"],),
        )
    ]
    return {
        "name": row["name"],
        "run_id": row["run_id"],
        "run_name": run["name"],
        "config_json": run["config_json"],
        "seed": row["seed"],
        "definition": json.loads(row["definition"]),
        "engine_binary": row["engine_binary"],
        "players": players,
        "matches": matches,
    }


def open_league(writer, config, build, variant="full", new=False, definition_path=None, divisions=None,
                base_budget=None):
    """Finds the active league of the database or makes one. Returns
    (ExhibitionSource, warnings). A league made with another engine binary
    is refused (ConfigError): start a new one with --new."""
    raw = load_definition_file(definition_path)
    definition = resolve_definition(raw, variant, root=config.root, divisions=divisions)
    warnings = []

    def find(store):
        return None if new else active_league(store)

    name = writer.run(find)
    if name is None:
        create_config = config
        budget_value = base_budget or definition.get("base_budget")
        if budget_value:
            create_config = config.with_base_budget(int(budget_value))
            definition = dict(definition, base_budget=int(budget_value))
        opening_set = openings_mod.load_openings(config=create_config)
        made = definition
        name = writer.run(lambda store: create_league(store, create_config, made, build, opening_set))
    data = writer.run(lambda store: load_league(store, name))
    league_cfg, changed = league_config(config, data["config_json"], data["definition"].get("base_budget"))
    if base_budget and int(base_budget) != int(league_cfg.base_budget):
        # Only a B that differs from the league's is worth a word.
        warnings.append("--base-budget는 새 리그를 만들 때만 씁니다(--new). 이 리그는 만들 때의 B로 둡니다")
    for section in changed:
        warnings.append(
            f"설정 파일의 [{section}]이 이 리그를 만들 때와 다릅니다. 이 리그는 만들 때의 설정을 씁니다. "
            "새 설정으로 두려면 --new"
        )
    stored_def = dict(data["definition"], base_budget=None)
    if stored_def.get("variant") == definition["variant"] and stored_def != dict(definition, base_budget=None):
        warnings.append(
            "시범 리그 정의(config/exhibition.toml)가 이 리그를 만들 때와 다릅니다. 이 리그는 만들 때의 정의를 씁니다. "
            "새 정의로 두려면 --new"
        )
    if data["engine_binary"] != build["binary_sha256"]:
        raise ConfigError(
            f"exhibition league {name} was made with another engine binary "
            f"({data['engine_binary'][:12]}..., now {build['binary_sha256'][:12]}...); games of one league "
            "are never mixed across builds: start a new league with --new"
        )
    source = ExhibitionSource(data, league_cfg)
    source.bind(writer)
    return source, warnings


# -- standings ---------------------------------------------------------------------


def _score(result, white):
    if result == "1-0":
        return 1.0 if white else 0.0
    if result == "0-1":
        return 0.0 if white else 1.0
    return 0.5


def league_standings(divisions, results):
    """LeagueTable of `results` (a pure function). `divisions`: list of
    {"number", "name", "players": [keys], "zones": [...]}."""
    tables = []
    for division in divisions:
        keys = list(division["players"])
        members = set(keys)
        stats = {
            key: {"key": key, "played": 0, "wins": 0, "draws": 0, "losses": 0, "points": 0.0, "recent": []}
            for key in keys
        }
        cross = {key: {other: [] for other in keys if other != key} for key in keys}
        mine = sorted(
            (r for r in results if r.white in members and r.black in members), key=lambda r: r.number
        )
        for r in mine:
            for key, white in ((r.white, True), (r.black, False)):
                other = r.black if white else r.white
                score = _score(r.result, white)
                row = stats[key]
                row["played"] += 1
                row["points"] += score
                if score == 1.0:
                    row["wins"] += 1
                    row["recent"].append("W")
                elif score == 0.0:
                    row["losses"] += 1
                    row["recent"].append("L")
                else:
                    row["draws"] += 1
                    row["recent"].append("D")
                cross[key][other].append(score)
        for key in keys:
            stats[key]["recent"] = stats[key]["recent"][-5:]
            stats[key]["sb"] = sum(
                sum(scores) * stats[other]["points"] for other, scores in cross[key].items()
            )

        def h2h(key, group):
            return sum(sum(cross[key][other]) for other in group if other != key)

        by_points = {}
        for key in keys:
            by_points.setdefault(stats[key]["points"], []).append(key)
        for group in by_points.values():
            for key in group:
                stats[key]["h2h"] = h2h(key, group)

        def sort_key(key):
            row = stats[key]
            return (-row["points"], -row["h2h"], -row["wins"], -row["sb"])

        ordered = sorted(keys, key=lambda k: (sort_key(k), k))
        rows = []
        for index, key in enumerate(ordered):
            row = stats[key]
            tied_above = index > 0 and sort_key(ordered[index - 1]) == sort_key(key)
            tied_below = index + 1 < len(ordered) and sort_key(ordered[index + 1]) == sort_key(key)
            rank = rows[-1]["rank"] if tied_above else index + 1
            out = dict(row)
            out["rank"] = rank
            out["tied"] = tied_above or tied_below
            out["zone"] = zone_of(division.get("zones") or [], index + 1, len(keys))
            rows.append(out)
        tables.append(
            {
                "number": division["number"],
                "name": division["name"],
                "rows": rows,
                "cross": {key: {other: list(scores) for other, scores in cross[key].items()} for key in keys},
                "zones": list(division.get("zones") or []),
            }
        )
    return LeagueTable(divisions=tables, counted=len(results))


def zone_of(zones, position, size):
    for zone in zones:
        if "top" in zone and position <= int(zone["top"]):
            return zone["kind"]
        if "bottom" in zone and position > size - int(zone["bottom"]):
            return zone["kind"]
    return None


def zone_boundaries(zones, size):
    """(kind, k): the top-k places are on one side of each boundary."""
    out = []
    for zone in zones:
        if "top" in zone:
            out.append((zone["kind"], int(zone["top"])))
        elif "bottom" in zone:
            out.append((zone["kind"], size - int(zone["bottom"])))
    return out


def stakes_for(table_division, remaining):
    """{player: [zone kinds at stake]} of one division (5.5): a boundary is
    at stake for a player when it is not decided yet and the points gap is
    within max(1, own remaining games / 4)."""
    rows = table_division["rows"]
    size = len(rows)
    points = {row["key"]: row["points"] for row in rows}
    ordered = [row["key"] for row in rows]
    out = {key: [] for key in ordered}
    for kind, k in zone_boundaries(table_division.get("zones") or [], size):
        if not 0 < k < size:
            continue
        for key in ordered:
            p = points[key]
            left = remaining.get(key, 0)
            others = [o for o in ordered if o != key]
            surely_in = sum(1 for o in others if points[o] + remaining.get(o, 0) >= p) < k
            surely_out = sum(1 for o in others if points[o] > p + left) >= k
            if surely_in or surely_out:
                continue
            position = ordered.index(key) + 1
            boundary = points[ordered[k]] if position <= k else points[ordered[k - 1]]
            if abs(p - boundary) <= max(1.0, left / 4.0):
                out[key].append(kind)
    return out


# -- the source ---------------------------------------------------------------------


class ExhibitionSource(RoundSource):
    def __init__(self, data, config):
        self.data = data
        self.config = config
        self.definition = data["definition"]
        self.name = data["name"]
        self.key = SOURCE_PREFIX + data["name"]
        self.run_name = data["run_name"]
        self.run_id = data["run_id"]
        self.seed = data["seed"]
        self.season = int(self.definition.get("season", 1))
        self.writer = None
        self.base_budget = config.base_budget
        self._players = {p["key"]: p for p in data["players"]}
        self._divisions = []
        for division in self.definition["divisions"]:
            keys = [p["key"] for p in data["players"] if p["division"] == division["number"]]
            self._divisions.append(
                {"number": division["number"], "name": division["name"], "players": keys,
                 "zones": division.get("zones") or []}
            )
        self._history = {}
        for division in self.definition["divisions"]:
            for player in division["players"]:
                self._history[player["key"]] = player.get("history") or {}
        self._rounds = {}
        for match in data["matches"]:
            self._rounds.setdefault(match["round"], []).append(match)
        self.round_count = max(self._rounds) if self._rounds else 0
        self._numbers = {}
        number = 0
        for round_index in sorted(self._rounds):
            for match in self._rounds[round_index]:
                for game_no in (1, 2):
                    number += 1
                    self._numbers[self.job_id(match, game_no)] = number
        self._built = {}

    # -- contract ------------------------------------------------------------------

    def bind(self, writer):
        self.writer = writer

    def describe(self):
        divisions = tuple(
            Division(
                number=d["number"],
                name=d["name"],
                size=len(d["players"]),
                zones=tuple(
                    Zone(kind=z["kind"], ranks=tuple(
                        range(1, int(z["top"]) + 1) if "top" in z
                        else range(len(d["players"]) - int(z["bottom"]) + 1, len(d["players"]) + 1)
                    ))
                    for z in d["zones"]
                ),
            )
            for d in self._divisions
        )
        competition = Competition(
            key=COMPETITION_KEY, name=self.definition.get("label", "시범 리그"), format="league",
            rounds=self.round_count, divisions=divisions,
        )
        return SourceInfo(name=self.name, season=self.season, competitions=(competition,),
                          label=self.definition.get("label", "시범 리그"))

    def players(self, season=None):
        out = []
        for key, row in self._players.items():
            profile = row["profile"]
            stage = profiles.talent_stage(profile)
            history = self._history.get(key) or {}
            if history:
                ago = history.get("awakened_seasons_ago")
                since = None if ago is None else self.season - int(ago)
                state = history.get("state", "normal")
            else:
                since = self.season if stage >= 1 else None
                state = "peak" if stage >= 1 else "normal"
            out.append(
                PlayerInfo(
                    key=key,
                    name=row["name"],
                    family=profiles.family_of(profile),
                    personality=dict(profile.get("personality") or {}),
                    abilities=dict(profile.get("abilities") or {}),
                    stage=stage,
                    state=state,
                    awakened_since=since,
                    division=row["division"],
                    history_declared=bool(history),
                    private={"profile": profile, "profile_hash": row["profile_hash"], "seat": row["seat"]},
                )
            )
        out.sort(key=lambda p: (p.division, self._players[p.key]["seat"]))
        return out

    def job_id(self, match, game_no):
        return (
            f"s{self.season}/r{match['round']:02d}/d{match['division']}/b{match['board']}/g{game_no}"
        )

    def game_seed(self, match, game_no):
        return derive_seed(self.seed, "exhibition-game", match["round"], match["division"], match["board"], game_no)

    def make_job(self, match, game_no):
        white, black = match["first_white"], match["first_black"]
        if game_no == 2:
            white, black = black, white
        return {
            "job_id": self.job_id(match, game_no),
            "white": {"profile": self._players[white]["profile"]},
            "black": {"profile": self._players[black]["profile"]},
            "opening": {"fen": match["opening_fen"], "id": match["opening_id"]},
            "seed": self.game_seed(match, game_no),
            "base_budget": self.base_budget,
            "tournament": "league",
            "referee_mode": "every_move",
            "detect_events": True,
            "meta": {
                "round": match["round"], "division": match["division"], "board": match["board"], "game": game_no,
            },
        }

    def round(self, index, computed=()):
        if index < 1 or index > self.round_count:
            return NoMoreRounds()
        if index in self._built:
            return self._built[index]
        fixtures = []
        for match in self._rounds[index]:
            key = f"s{self.season}/r{index:02d}/d{match['division']}/b{match['board']}"
            games = []
            for game_no in (1, 2):
                job = self.make_job(match, game_no)
                games.append(
                    GameSlot(
                        job_id=job["job_id"],
                        number=self._numbers[job["job_id"]],
                        white=job["white"]["profile"]["name"],
                        black=job["black"]["profile"]["name"],
                        job=job,
                        game_no=game_no,
                    )
                )
            m = Match(
                key=key, division=match["division"], board=match["board"],
                players=(match["first_white"], match["first_black"]), games=tuple(games),
                opening={"id": match["opening_id"], "fen": match["opening_fen"]},
            )
            fixtures.append(Fixture(key=key, kind="single", sides=m.players, matches=(m,)))
        built = Round(index=index, label=f"{index}라운드", competition=COMPETITION_KEY, stage="regular",
                      fixtures=tuple(fixtures))
        self._built[index] = built
        return built

    def standings(self, competition=COMPETITION_KEY, results=()):
        return league_standings(self._divisions, list(results))

    def ratings(self, results=()):
        return RatingBook(self.definition.get("elo_start", 1500), self.definition.get("elo_k", 20),
                          list(self._players), list(results))

    def stakes(self, round_, standings):
        remaining = {}
        for index in range(round_.index, self.round_count + 1):
            for match in self._rounds.get(index, []):
                for key in (match["first_white"], match["first_black"]):
                    remaining[key] = remaining.get(key, 0) + 2
        at_stake = {}
        for division in standings.divisions:
            at_stake.update(stakes_for(division, remaining))
        out = {}
        for match in round_.matches():
            keys = [key for key in match.players if at_stake.get(key)]
            reasons = sorted({kind for key in match.players for kind in at_stake.get(key, [])})
            out[match.key] = Stakes(players=tuple(keys), reasons=tuple(reasons))
        return out

    # -- helpers for the spectator --------------------------------------------------------

    def profile_hash(self, key):
        return self._players[key]["profile_hash"]

    def opening_info(self, job):
        """{"id", "fen", "ref_cp"} of a job's opening; the score is the
        opening set's (shown before the game, never the game's own)."""
        if not hasattr(self, "_opening_ref"):
            self._opening_ref = {}
            try:
                for index, opening in enumerate(openings_mod.load_openings(config=self.config)):
                    self._opening_ref[str(opening.get("id", index))] = opening.get("ref_cp")
            except ConfigError:
                pass
        opening = job.get("opening") or {}
        return {
            "id": opening.get("id"),
            "fen": opening.get("fen"),
            "ref_cp": self._opening_ref.get(str(opening.get("id"))),
        }

    def all_job_ids(self):
        return list(self._numbers)

    def job_budgets(self, job):
        """Base and increment of both sides, computed from the job the same
        way the runner does (the header of a game that is not shown yet must
        not depend on whether it has been computed)."""
        out = {}
        tournament = self.config.tournament_permille(job.get("tournament"))
        for side in ("white", "black"):
            b = budget_mod.player_budget(
                job[side]["profile"], self.config, base_budget=job.get("base_budget"), tournament=tournament
            )
            out[side] = {"base": b["base"], "inc": b["inc"]}
        return out
