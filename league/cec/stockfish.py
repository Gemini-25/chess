"""Stockfish adapter (measurement only; Stockfish never plays in the league).

Stockfish plays through `cec.game` like any other player: a foreign UCI
engine with `UCI_LimitStrength` / `UCI_Elo` and a fixed number of nodes per
move. Its weakened play is random (seeded from the clock inside Stockfish),
so these games are the one exception to reproducibility.
"""

import os

from .config import ConfigError
from .uci import EngineFailure, UciEngine

ELO_MIN = 1320
ELO_MAX = 3190


def stockfish_player(config, elo=None, nodes=None, name=None):
    """A player spec for Stockfish at `UCI_Elo` = `elo` (None: full
    strength) searching `nodes` nodes per move."""
    settings = config.stockfish
    if nodes is None:
        nodes = int(settings.get("nodes_per_move", 200000))
    options = {
        "Threads": int(settings.get("threads", 1)),
        "Hash": int(settings.get("hash_mb", 16)),
    }
    if elo is not None:
        elo = int(elo)
        if not ELO_MIN <= elo <= ELO_MAX:
            raise ConfigError(f"UCI_Elo must be within {ELO_MIN}..{ELO_MAX}, got {elo}")
        options["UCI_LimitStrength"] = True
        options["UCI_Elo"] = elo
    label = name or ("stockfish" if elo is None else f"stockfish-{elo}")
    return {
        "kind": "uci",
        "name": label,
        "command": [config.stockfish_path],
        "options": options,
        "clock": "fixed_nodes",
        "nodes_per_move": int(nodes),
    }


def stockfish_available(config):
    path = config.stockfish_path
    return os.path.isfile(path) and os.access(path, os.X_OK)


def stockfish_version(config):
    """The `id name` of the configured Stockfish, or None."""
    if not stockfish_available(config):
        return None
    engine = UciEngine([config.stockfish_path], name="stockfish")
    try:
        engine.start()
        return engine.id_name or None
    except (EngineFailure, ConfigError):
        return None
    finally:
        engine.close()
