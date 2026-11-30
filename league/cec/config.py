"""League configuration: reads config/league.toml with tomllib.

The configuration is a plain nested dict (picklable, JSON-serialisable) plus
the repository root that relative paths are resolved against. Multipliers are
written as decimals in the file and converted to integer permille here, so
that budgets never depend on floating-point rounding.
"""

import copy
import hashlib
import json
import math
import os
import shutil
import tomllib

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_CONFIG_PATH = os.path.join(REPO_ROOT, "config", "league.toml")

REFEREE_MODES = ("every_move", "on_demand", "off")

# Environment variables that override paths (handy for tests and CI).
ENV_ENGINE = "CEC_ENGINE"
ENV_STOCKFISH = "CEC_STOCKFISH"


class ConfigError(Exception):
    """The configuration, a profile or a job is unusable."""


EXCHANGE_MIN_PERMILLE = 250
EXCHANGE_MAX_PERMILLE = 4000
TALENT_MIN_PERMILLE = 1000
TALENT_MAX_PERMILLE = 32000


def to_permille(value):
    """Converts a decimal multiplier (1.0, 0.75, 4) to integer permille."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"expected a number, got {value!r}")
    if isinstance(value, float) and not math.isfinite(value):
        raise ConfigError(f"expected a finite number, got {value!r}")
    result = int(round(value * 1000))
    if result <= 0:
        raise ConfigError(f"multiplier must be positive, got {value!r}")
    return result


def _deep_update(target, source):
    for key, value in source.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _deep_update(target[key], value)
        else:
            target[key] = copy.deepcopy(value)


class Config:
    """The loaded configuration.

    `data` is the parsed TOML document; `root` is the directory relative
    paths are resolved against (the repository root by default).
    """

    def __init__(self, data, root=REPO_ROOT, path=None):
        self.data = data
        self.root = root
        self.path = path
        self._calc_table = None
        self.validate()

    # -- loading -----------------------------------------------------------

    @classmethod
    def load(cls, path=None, overrides=None, root=None):
        path = path or DEFAULT_CONFIG_PATH
        try:
            with open(path, "rb") as handle:
                data = tomllib.load(handle)
        except OSError as exc:
            raise ConfigError(f"cannot read configuration {path}: {exc}") from exc
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"invalid configuration {path}: {exc}") from exc
        if overrides:
            _deep_update(data, overrides)
        if root is None:
            root = os.path.dirname(os.path.dirname(os.path.abspath(path)))
            if not os.path.isdir(os.path.join(root, "config")):
                root = REPO_ROOT
        return cls(data, root=root, path=path)

    def with_overrides(self, overrides):
        """A copy with `overrides` (a nested dict) merged in."""
        data = copy.deepcopy(self.data)
        _deep_update(data, overrides)
        return Config(data, root=self.root, path=self.path)

    def with_base_budget(self, base_budget):
        return self.with_overrides({"budget": {"base_budget": int(base_budget)}})

    def __getstate__(self):
        return {"data": self.data, "root": self.root, "path": self.path}

    def __setstate__(self, state):
        self.data = state["data"]
        self.root = state["root"]
        self.path = state["path"]
        self._calc_table = None

    def snapshot(self):
        """Canonical JSON text of the whole configuration (stored per run)."""
        return json.dumps(self.data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)

    # Sections that shape a game. Paths, watchdog times and the number of
    # concurrent games do not: changing them never changes a stored game.
    IDENTITY_SECTIONS = ("budget", "armageddon", "talent", "referee", "adjudication", "events")

    def identity(self):
        """The part of the configuration that decides how games are played
        and judged, as a plain dict."""
        data = {name: copy.deepcopy(self.data.get(name, {})) for name in self.IDENTITY_SECTIONS}
        data["engine"] = {"hash_mb": self.data["engine"].get("hash_mb")}
        return data

    def identity_hash(self):
        """SHA-256 of `identity()`. Two configurations with the same hash
        play the same games; a run is tied to one such hash."""
        text = json.dumps(self.identity(), sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        return hashlib.sha256(text.encode("ascii")).hexdigest()

    # -- validation --------------------------------------------------------

    def validate(self):
        for section in ("budget", "referee", "adjudication", "events", "openings", "engine"):
            if not isinstance(self.data.get(section), dict):
                raise ConfigError(f"configuration section [{section}] is missing")
        if not isinstance(self.base_budget, int) or self.base_budget < 1:
            raise ConfigError("budget.base_budget must be a positive integer")
        if self.referee_mode not in REFEREE_MODES:
            raise ConfigError(f"referee.mode must be one of {REFEREE_MODES}")
        for level in range(1, 21):
            self.calc_permille(level)
        # Spec ranges: exchange rates 0.25..4 ("가문별 예산 환율"; a family
        # beyond 4 needs another search, not a larger rate), talent budget
        # multipliers 1..32 ("상한 32배"; below 1 the pack strength is
        # lowered instead), pack strengths 0..3.
        for name, permille in self.exchange_rates().items():
            if not EXCHANGE_MIN_PERMILLE <= permille <= EXCHANGE_MAX_PERMILLE:
                raise ConfigError(
                    f"budget.exchange_rate.{name} = {permille / 1000:g} is outside "
                    f"{EXCHANGE_MIN_PERMILLE / 1000:g}..{EXCHANGE_MAX_PERMILLE / 1000:g}"
                )
        talent = self.data.get("talent", {})
        for family, row in (talent.get("budget_mult") or {}).items():
            for key, value in (row or {}).items():
                permille = to_permille(value)
                if not TALENT_MIN_PERMILLE <= permille <= TALENT_MAX_PERMILLE:
                    raise ConfigError(
                        f"talent.budget_mult.{family}.{key} = {value} is outside "
                        f"{TALENT_MIN_PERMILLE / 1000:g}..{TALENT_MAX_PERMILLE / 1000:g}"
                    )
        for family, row in (talent.get("pack_level") or {}).items():
            for key, value in (row or {}).items():
                if key not in ("stage2", "stage3") or isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 3:
                    raise ConfigError(f"talent.pack_level.{family}.{key} = {value!r}: stage2/stage3 take 0..3")

    # -- paths -------------------------------------------------------------

    def resolve(self, path):
        """Resolves a path from the configuration against the root."""
        if os.path.isabs(path):
            return path
        return os.path.normpath(os.path.join(self.root, path))

    @property
    def engine_path(self):
        path = os.environ.get(ENV_ENGINE) or self.resolve(self.data["engine"]["path"])
        if os.name == "nt" and not path.lower().endswith(".exe") and not os.path.exists(path):
            path += ".exe"
        return path

    @property
    def stockfish_path(self):
        """$CEC_STOCKFISH, else [stockfish] path. A bare program name
        ("stockfish") is looked up on PATH; any other relative path in the
        file is read against the root."""
        from_env = os.environ.get(ENV_STOCKFISH)
        value = from_env or self.data.get("stockfish", {}).get("path", "stockfish")
        if os.path.basename(value) == value:
            found = shutil.which(value)
            if found:
                return found
        path = value if from_env else self.resolve(value)
        if os.name == "nt" and not path.lower().endswith(".exe") and not os.path.exists(path):
            path += ".exe"
        return path

    @property
    def referee_profile_path(self):
        return self.resolve(self.data["referee"]["profile"])

    @property
    def openings_path(self):
        return self.resolve(self.data["openings"]["file"])

    # -- budgets -----------------------------------------------------------

    @property
    def base_budget(self):
        return self.data["budget"]["base_budget"]

    @property
    def base_moves(self):
        return int(self.data["budget"].get("base_moves", 30))

    @property
    def increment_permille(self):
        return to_permille(self.data["budget"].get("increment", 0.5))

    @property
    def average_moves(self):
        return int(self.data["budget"].get("average_moves", 60))

    def exchange_permille(self, family):
        rates = self.data["budget"].get("exchange_rate", {})
        return to_permille(rates.get(family, rates.get("default", 1.0)))

    def exchange_rates(self):
        """All configured exchange rates as {family: permille}."""
        rates = self.data["budget"].get("exchange_rate", {})
        return {name: to_permille(value) for name, value in sorted(rates.items())}

    def known_families(self):
        """Family names the configuration has an exchange rate for."""
        rates = self.data["budget"].get("exchange_rate", {})
        return sorted(name for name in rates if name != "default")

    @property
    def league_families(self):
        """The families of the league in display order ([families] league)."""
        names = self.data.get("families", {}).get("league")
        if not names:
            names = ["alphabeta", "human", "knowledge", "mcts", "planner"]
        if not isinstance(names, list) or not all(isinstance(n, str) and n for n in names):
            raise ConfigError("families.league must be a list of family names")
        if len(set(names)) != len(names):
            raise ConfigError("families.league names a family twice")
        return list(names)

    def calc_permille(self, level):
        """Budget multiplier of a calc ability level (1..20) in permille."""
        if self._calc_table is None:
            calc = self.data["budget"].get("calc", {})
            neutral = int(calc.get("neutral", 10))
            low = float(calc.get("min_mult", 0.7))
            high = float(calc.get("max_mult", 1.4))
            if not (1 < neutral < 20) or low <= 0 or high <= 0:
                raise ConfigError("budget.calc is invalid")
            table = {}
            for lvl in range(1, 21):
                if lvl <= neutral:
                    mult = math.exp(math.log(low) * (neutral - lvl) / (neutral - 1))
                else:
                    mult = math.exp(math.log(high) * (lvl - neutral) / (20 - neutral))
                table[lvl] = int(round(mult * 1000))
            table[1] = to_permille(low)
            table[neutral] = 1000
            table[20] = to_permille(high)
            self._calc_table = table
        level = max(1, min(20, int(level)))
        return self._calc_table[level]

    def tournament_permille(self, name):
        """Tournament multiplier by name, or a permille integer as is."""
        if isinstance(name, int) and not isinstance(name, bool):
            if name <= 0:
                raise ConfigError("tournament multiplier must be positive")
            return name
        table = self.data["budget"].get("tournament", {})
        if name is None:
            name = "league"
        if name not in table:
            raise ConfigError(f"unknown tournament multiplier {name!r}")
        return to_permille(table[name])

    def tournament_names(self):
        return sorted(self.data["budget"].get("tournament", {}))

    def talent_permille(self, family, stage):
        """Talent budget multiplier of an awakening stage in permille."""
        stage = max(0, min(3, int(stage)))
        if stage == 0:
            return 1000
        table = self.data.get("talent", {}).get("budget_mult", {})
        row = table.get(family) or table.get("default") or {}
        fallback = {1: 1.0, 2: 1.0, 3: 2.0}[stage]
        return to_permille(row.get(f"stage{stage}", fallback))

    def pack_level(self, family, stage):
        """Family pack strength of an awakening stage (spec "배율 맞추기":
        a family that would need a multiplier below 1 lowers the pack
        strength instead; the confirmed values live here). Stage 2 and 3
        default to pack levels 2 and 3, the other stages have no pack."""
        stage = max(0, min(3, int(stage)))
        if stage < 2:
            return 0
        table = self.data.get("talent", {}).get("pack_level", {})
        row = table.get(family) or table.get("default") or {}
        return int(row.get(f"stage{stage}", stage))

    def style_window_cp(self, stage):
        windows = self.data.get("talent", {}).get("style_window_cp", [20, 25, 30, 35])
        stage = max(0, min(len(windows) - 1, int(stage)))
        return int(windows[stage])

    # -- referee, adjudication, events --------------------------------------

    @property
    def referee_mode(self):
        return self.data["referee"].get("mode", "every_move")

    @property
    def referee(self):
        return self.data["referee"]

    @property
    def adjudication(self):
        return self.data["adjudication"]

    @property
    def events(self):
        return self.data["events"]

    @property
    def openings(self):
        return self.data["openings"]

    @property
    def armageddon(self):
        return self.data.get("armageddon", {})

    @property
    def stockfish(self):
        return self.data.get("stockfish", {})

    @property
    def engine(self):
        return self.data["engine"]

    # -- running -----------------------------------------------------------

    @property
    def concurrency(self):
        value = int(self.data.get("run", {}).get("concurrency", 0))
        if value > 0:
            return value
        return max(1, (os.cpu_count() or 2) - 1)


def load_config(path=None, overrides=None):
    return Config.load(path, overrides)


# -- screen settings (the spectator) ------------------------------------------

SCREEN_LOCAL_NAME = "screen-local.toml"

SCREEN_DEFAULTS = {
    "host": "0.0.0.0",
    "port": 8765,
    "public_host": "",
    "password": "",
    "move_pause_min_s": 1.0,
    "move_pause_max_s": 3.0,
    "move_pause_base_s": 1.2,
    "move_pause_per_change_s": 0.4,
    "move_pause_per_line_s": 0.15,
    "round_intro_s": 10,
    "pregame_s": 6,
    "postgame_s": 8,
    "round_outro_s": 15,
    "skip_outro_s": 5,
    "director": {
        "rating_gaps": [50, 100, 200],
        "swing_cp": [150, 300],
        "swing_plies": 16,
        "min_dwell_s": 45,
    },
}


class ScreenSettings:
    """The [screen] settings of the spectator, kept apart from `Config.data`.

    `config/league.toml` [screen] is read first, then the optional
    `config/screen-local.toml` [screen] (ignored by git; the control password
    lives there) on top. Nothing here goes into `runs.config_json`, and
    [screen] is not an identity section: changing it never changes a game.
    """

    def __init__(self, data):
        self.data = data

    @classmethod
    def load(cls, config_path=None, local_path=None):
        config_path = config_path or DEFAULT_CONFIG_PATH
        data = copy.deepcopy(SCREEN_DEFAULTS)
        for path in (config_path, local_path or os.path.join(os.path.dirname(config_path), SCREEN_LOCAL_NAME)):
            if not os.path.isfile(path):
                continue
            try:
                with open(path, "rb") as handle:
                    section = tomllib.load(handle).get("screen") or {}
            except (OSError, tomllib.TOMLDecodeError) as exc:
                raise ConfigError(f"cannot read the [screen] settings of {path}: {exc}") from exc
            if not isinstance(section, dict):
                raise ConfigError(f"{path}: [screen] must be a table")
            _deep_update(data, section)
        settings = cls(data)
        settings.validate()
        return settings

    def validate(self):
        lo, hi = self.pause_min_ms, self.pause_max_ms
        if not 0 < lo <= hi:
            raise ConfigError("screen.move_pause_min_s must be positive and at most move_pause_max_s")
        if not 0 < int(self.data["port"]) < 65536:
            raise ConfigError("screen.port must be within 1..65535")
        for key in ("round_intro_s", "pregame_s", "postgame_s", "round_outro_s", "skip_outro_s"):
            if float(self.data[key]) < 0:
                raise ConfigError(f"screen.{key} must not be negative")

    def __getitem__(self, key):
        return self.data[key]

    def get(self, key, default=None):
        return self.data.get(key, default)

    def _ms(self, key):
        return int(round(float(self.data[key]) * 1000))

    @property
    def pause_min_ms(self):
        return self._ms("move_pause_min_s")

    @property
    def pause_max_ms(self):
        return self._ms("move_pause_max_s")

    @property
    def pause_base_ms(self):
        return self._ms("move_pause_base_s")

    @property
    def pause_per_change_ms(self):
        return self._ms("move_pause_per_change_s")

    @property
    def pause_per_line_ms(self):
        return self._ms("move_pause_per_line_s")

    def phase_ms(self, name):
        """Length of a phase in virtual milliseconds: round_intro,
        pregame, postgame, round_outro, skip_outro."""
        return self._ms(f"{name}_s")

    @property
    def password(self):
        return str(self.data.get("password") or "")
