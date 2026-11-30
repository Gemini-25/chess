"""PGN export of stored games (spec "기록과 통계": "PGN으로 내보낼 수 있다").

A stored game has the SAN of every move, so nothing has to be replayed. The
tags are the seven standard ones plus what identifies the game in the league
(run, job, seed, B, termination) and, for a game that starts from an opening
position, `SetUp` and `FEN` (for a game continued from prefix moves this is
the position in which play started). Each move carries a comment with the mover's
own score, the nodes it used and, when the referee was asked, the referee's
score: `{+0.31/9 20000n ref +0.25}`. Scores are in pawns from White's point
of view.

    python -m cec pgn --db FILE.sqlite [--run NAME] [--job JOB] [--out FILE.pgn]
"""

import os
import sys

from .config import ConfigError
from .game import STARTPOS_FEN
from .store import Store

TERMINATION_TEXT = {
    "checkmate": "checkmate",
    "stalemate": "stalemate",
    "draw_insufficient": "insufficient material",
    "draw_50move": "fifty-move rule",
    "draw_repetition": "threefold repetition",
    "adjudication_resign": "adjudication (resignation)",
    "adjudication_draw": "adjudication (draw)",
    "move_cap": "move cap",
    "illegal_move": "illegal move",
    "budget": "out of budget",
    "no_response": "no response",
    "crash": "engine crash",
    "protocol": "unintelligible answer",
}


def _escape(text):
    return str(text).replace("\\", "\\\\").replace('"', '\\"')


def _pawns(cp):
    return f"{cp / 100:+.2f}"


def _score_text(cp, mate):
    if mate is not None:
        return f"#{mate:+d}"
    if cp is None:
        return None
    return _pawns(cp)


def move_comment(move):
    """`{own score/depth nodes ref score}` of one stored move, or ""."""
    parts = []
    own = _score_text(move.get("score_cp"), move.get("score_mate"))
    if own is not None:
        depth = move.get("depth")
        parts.append(own if depth is None else f"{own}/{depth}")
    if move.get("book"):
        parts.append("book")
    elif move.get("nodes") is not None:
        parts.append(f"{move['nodes']}n")
    ref = _score_text(move.get("ref_cp"), move.get("ref_mate"))
    if ref is not None:
        parts.append(f"ref {ref}")
    return "{" + " ".join(parts) + "}" if parts else ""


def game_to_pgn(game, run_name=None, comments=True):
    """PGN text of one game as returned by `Store.load_game`."""
    fen = game.get("opening_fen") or STARTPOS_FEN
    if game.get("prefix_moves"):
        # A game that was continued from prefix moves (for example an
        # adjudicated game played on by two referees) has records, and SAN,
        # only for the moves after them: it is exported from the position
        # in which play started.
        if not game.get("start_fen"):
            raise ConfigError(f"game {game.get('job_id')!r} has prefix moves but no start position")
        fen = game["start_fen"]
    fields = fen.split()
    try:
        number = int(fields[5]) if len(fields) > 5 else 1
    except ValueError:
        number = 1
    white_to_move = len(fields) < 2 or fields[1] == "w"
    tags = [
        ("Event", run_name or "CEC"),
        ("Site", "?"),
        ("Date", (game.get("started_at") or "????-??-??")[:10].replace("-", ".")),
        ("Round", game.get("job_id") or "?"),
        ("White", game.get("white_name") or "?"),
        ("Black", game.get("black_name") or "?"),
        ("Result", game["result"]),
    ]
    if fen != STARTPOS_FEN:
        tags += [("SetUp", "1"), ("FEN", fen)]
    tags += [
        ("Termination", TERMINATION_TEXT.get(game["termination"], game["termination"])),
        ("PlyCount", str(len(game["moves"]))),
        ("Seed", str(game.get("seed"))),
        ("BaseBudget", str(game.get("base_budget"))),
        ("EngineBuild", str(game.get("engine_build"))),
        ("WhiteProfile", str(game.get("white_hash"))),
        ("BlackProfile", str(game.get("black_hash"))),
    ]
    if game.get("opening_id") is not None:
        tags.append(("Opening", str(game["opening_id"])))
    lines = [f'[{name} "{_escape(value)}"]' for name, value in tags]
    lines.append("")

    tokens = []
    first = True
    for move in game["moves"]:
        san = move.get("san")
        if not san:
            raise ConfigError(f"game {game.get('job_id')!r} has a move without SAN (ply {move.get('ply')})")
        if white_to_move:
            tokens.append(f"{number}.")
        elif first:
            tokens.append(f"{number}...")
        tokens.append(san)
        if comments:
            comment = move_comment(move)
            if comment:
                tokens.append(comment)
        if not white_to_move:
            number += 1
        white_to_move = not white_to_move
        first = False
    tokens.append(game["result"])

    line = ""
    for token in tokens:
        if line and len(line) + 1 + len(token) > 79:
            lines.append(line)
            line = token
        else:
            line = token if not line else f"{line} {token}"
    if line:
        lines.append(line)
    return "\n".join(lines) + "\n"


def export_pgn(db_path, run_name=None, job_id=None, comments=True):
    """PGN text of the stored games of a database (optionally one run, one
    job), in run and job order. Raises `ConfigError` when nothing matches."""
    chunks = []
    with Store(db_path, readonly=True) as store:
        runs = {row["id"]: row["name"] for row in store.db.execute("SELECT id, name FROM runs")}
        if run_name is not None and run_name not in runs.values():
            raise ConfigError(f"run {run_name!r} is not in {db_path} (runs: {', '.join(sorted(runs.values())) or 'none'})")
        for run_id in sorted(runs):
            if run_name is not None and runs[run_id] != run_name:
                continue
            for row in store.games(run_id):
                if job_id is not None and row["job_id"] != job_id:
                    continue
                chunks.append(game_to_pgn(store.load_game(row["id"]), runs[run_id], comments))
    if not chunks:
        raise ConfigError("no stored game matches")
    return "\n".join(chunks)


def has_broadcast(db_path):
    """True when the file belongs to the spectator (bc_state rows): it holds
    games that were computed ahead of the broadcast."""
    import contextlib
    import sqlite3

    uri = __import__("pathlib").Path(os.path.abspath(db_path)).as_uri() + "?mode=ro"
    try:
        with contextlib.closing(sqlite3.connect(uri, uri=True)) as db:
            row = db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'bc_state'").fetchone()
            return row is not None and db.execute("SELECT 1 FROM bc_state LIMIT 1").fetchone() is not None
    except sqlite3.DatabaseError:
        return False


def main(args):
    if getattr(args, "spoilers", False) is False and os.path.isfile(args.db) and has_broadcast(args.db):
        print(
            f"{os.path.abspath(args.db)} belongs to the spectator: it holds games that have not been broadcast "
            "yet. The PGN would show their results; add --spoilers to export it anyway",
            file=sys.stderr,
        )
        return 2
    text = export_pgn(args.db, args.run, args.job, comments=not args.no_comments)
    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        print(f"wrote {text.count('[Event ')} game(s) to {args.out}")
    else:
        sys.stdout.write(text)
    return 0
