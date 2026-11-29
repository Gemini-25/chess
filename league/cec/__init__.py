"""Chess Engine Championship: the minimal match runner (milestone 2).

Standard library only at runtime. Modules:

    config     league configuration (config/league.toml)
    seeds      deterministic seed derivation and a small portable RNG
    budget     node budgets of players and the referee (integer arithmetic)
    profiles   player profiles, hashes, test and random profiles
    build      engine build hash (git commit of engine/ plus a dirty flag)
    uci        UCI process wrapper with watchdog and crash detection
    adjudication  resign / draw adjudication state machine
    events     blunder, sacrifice and reversal detection, accuracy loss
    game       one game on the node clock with the referee
    store      SQLite storage (single writer, WAL)
    batch      many games in parallel worker processes, resumable
    elo        Elo maths over colour-swapped opening pairs, rating fits
    openings   opening set generation with the referee
    stockfish  Stockfish adapter (measurement only)
    measure    helpers shared by the measurement tools
"""

__version__ = "0.2.0"
