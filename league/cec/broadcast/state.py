"""The broadcast position in the database (bc_state, bc_games, bc_meta,
bc_log). docs/m5-spectator.md 6.7, 13.

The true broadcast position is per game the number of moves shown
(visible_ply) and the phase, plus the round's phase: never recomputed from
virtual time, so changing the pause settings never takes back a shown move.
All functions here run in the writer thread (fn(store)).
"""

import contextlib
import json
import os
import sys
import time

BEAT_FRESH_S = 5.0


def _json(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def save_position(store, source_key, state, games, run_id):
    """Writes the room state and the given game rows in one transaction.
    `state`: dict with mode, paused, started, round, phase, phase_ms.
    `games`: [(job_id, round, phase, phase_ms, visible_ply, done_seq)]."""
    with store.db:
        store.db.execute(
            "INSERT OR REPLACE INTO bc_state (source, mode, paused, started, round, phase, phase_ms, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                source_key,
                state["mode"],
                1 if state["paused"] else 0,
                1 if state["started"] else 0,
                int(state["round"]),
                state["phase"],
                int(state["phase_ms"]),
                _now(),
            ),
        )
        store.db.executemany(
            "INSERT OR REPLACE INTO bc_games (source, job_id, round, phase, phase_ms, visible_ply, game_id, done_seq) "
            "VALUES (?, ?, ?, ?, ?, ?, (SELECT id FROM games WHERE run_id = ? AND job_id = ?), ?)",
            [
                (source_key, job_id, rnd, phase, int(phase_ms), int(ply), run_id, job_id, done_seq)
                for job_id, rnd, phase, phase_ms, ply, done_seq in games
            ],
        )


def load_position(store, source_key):
    """(state dict or None, {job_id: row dict})."""
    row = store.db.execute("SELECT * FROM bc_state WHERE source = ?", (source_key,)).fetchone()
    state = None if row is None else dict(row)
    games = {
        r["job_id"]: dict(r)
        for r in store.db.execute("SELECT * FROM bc_games WHERE source = ?", (source_key,))
    }
    return state, games


def stored_results(store, run_id):
    """Every stored game of a run: {job_id: (result, termination, plies)}."""
    rows = store.db.execute(
        "SELECT job_id, result, termination, plies, white_hash, black_hash FROM games WHERE run_id = ?", (run_id,)
    )
    return {r["job_id"]: dict(r) for r in rows}


def load_records(store, run_id, job_ids):
    """Full records of stored games (with info lines and, when made, the
    commentary), {job_id: record}."""
    out = {}
    for job_id in job_ids:
        row = store.db.execute(
            "SELECT id FROM games WHERE run_id = ? AND job_id = ?", (run_id, job_id)
        ).fetchone()
        if row is not None:
            record = store.load_game(row["id"])
            attach_commentary(store, row["id"], record)
            out[job_id] = record
    return out


def read_record(db_path, run_id, job_id):
    """One stored game, read with a short read-only connection (any thread;
    the caller makes sure the game's broadcast is over)."""
    from ..store import Store

    with contextlib.closing(Store(db_path, readonly=True)) as store:
        row = store.db.execute("SELECT id FROM games WHERE run_id = ? AND job_id = ?", (run_id, job_id)).fetchone()
        return None if row is None else store.load_game(row["id"])


def attach_commentary(store, game_id, record):
    """Puts the stored commentary of a game into its record: cm_events
    (confirmed runner events and derived events, in the order they become
    known), cm_lines and cm_digest. Nothing when none was made yet."""
    from ..commentary import BIG, detect

    lines = [
        {
            "seq": r["seq"], "ply": r["ply"], "at_ply": r["at_ply"], "after_end": bool(r["after_end"]),
            "kind": r["kind"], "side": r["side"], "template": r["template"], "text": r["text"],
            "level": "big" if r["kind"] in BIG else "normal", "data": json.loads(r["data_json"] or "{}"),
        }
        for r in store.db.execute("SELECT * FROM commentary WHERE game_id = ? ORDER BY seq", (game_id,))
    ]
    derived = [
        {
            "kind": r["kind"], "ply": r["ply"], "at_ply": r["at_ply"], "after_end": bool(r["after_end"]),
            "side": r["side"], "data": json.loads(r["data_json"] or "{}"),
        }
        for r in store.db.execute("SELECT * FROM derived_events WHERE game_id = ? ORDER BY seq", (game_id,))
    ]
    if not lines and not derived:
        return record
    events = detect.runner_events(record) + derived
    events.sort(key=detect.order_key)
    record["cm_events"] = events
    record["cm_lines"] = lines
    record["cm_digest"] = (lines[0]["data"].get("templates") if lines else None)
    return record


def save_commentary(store, run_id, job_id, derived, lines):
    """Writes (replaces) the derived events and commentary lines of a game."""
    row = store.db.execute("SELECT id FROM games WHERE run_id = ? AND job_id = ?", (run_id, job_id)).fetchone()
    if row is None:
        return
    game_id = row["id"]
    with store.db:
        store.db.execute("DELETE FROM derived_events WHERE game_id = ?", (game_id,))
        store.db.execute("DELETE FROM commentary WHERE game_id = ?", (game_id,))
        store.db.executemany(
            "INSERT INTO derived_events (game_id, seq, ply, at_ply, after_end, kind, side, data_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (game_id, seq, e["ply"], e["at_ply"], 1 if e["after_end"] else 0, e["kind"], e.get("side"),
                 _json(e.get("data") or {}))
                for seq, e in enumerate(derived)
            ],
        )
        store.db.executemany(
            "INSERT INTO commentary (game_id, seq, ply, at_ply, after_end, kind, side, template, text, data_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (game_id, line["seq"], line["ply"], line["at_ply"], 1 if line["after_end"] else 0, line["kind"],
                 line.get("side"), line["template"], line["text"], _json(line.get("data") or {}))
                for line in lines
            ],
        )


def comment_kinds(store, run_id):
    """{job_id: sorted commentary kinds} of every game of a run (the replay
    list filters by them)."""
    out = {}
    rows = store.db.execute(
        "SELECT g.job_id AS job_id, c.kind AS kind FROM commentary c JOIN games g ON g.id = c.game_id "
        "WHERE g.run_id = ?",
        (run_id,),
    )
    for row in rows:
        out.setdefault(row["job_id"], set()).add(row["kind"])
    return {job_id: sorted(kinds) for job_id, kinds in out.items()}


def log_control(store, source_key, action, client, allowed, detail=None):
    with store.db:
        store.db.execute(
            "INSERT INTO bc_log (at, source, action, client, allowed, detail) VALUES (?, ?, ?, ?, ?, ?)",
            (_now(), source_key, action, client, 1 if allowed else 0, detail),
        )


# -- the single-instance beat (4.5) ---------------------------------------------------------

INSTANCE_KEYS = ("instance_pid", "instance_port", "instance_nonce", "instance_beat")


def write_beat(store, pid, port, nonce):
    with store.db:
        store.db.executemany(
            "INSERT OR REPLACE INTO bc_meta (key, value) VALUES (?, ?)",
            [
                ("instance_pid", str(pid)),
                ("instance_port", str(port)),
                ("instance_nonce", nonce),
                ("instance_beat", repr(time.time())),
            ],
        )


def clear_beat(store, nonce):
    with store.db:
        row = store.db.execute("SELECT value FROM bc_meta WHERE key = 'instance_nonce'").fetchone()
        if row is not None and row[0] == nonce:
            store.db.execute(
                "DELETE FROM bc_meta WHERE key IN (%s)" % ",".join("?" * len(INSTANCE_KEYS)), INSTANCE_KEYS
            )


def read_beat(store):
    """{pid, port, nonce, beat} of a running server, or None."""
    rows = dict(
        store.db.execute(
            "SELECT key, value FROM bc_meta WHERE key IN (%s)" % ",".join("?" * len(INSTANCE_KEYS)), INSTANCE_KEYS
        ).fetchall()
    )
    if "instance_beat" not in rows:
        return None
    try:
        return {
            "pid": int(rows.get("instance_pid", "0")),
            "port": int(rows.get("instance_port", "0")),
            "nonce": rows.get("instance_nonce", ""),
            "beat": float(rows["instance_beat"]),
        }
    except ValueError:
        return None


def pid_alive(pid):
    """Whether process `pid` runs (best effort, never signals it)."""
    pid = int(pid or 0)
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() == 5  # access denied: it exists
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)  # POSIX only (guarded above): signal 0 only checks
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def claim_instance(store, pid, nonce, alive=pid_alive, now=None):
    """Claims the database for this server in one write transaction (in the
    writer thread, before anything else is written): None when claimed,
    else the beat of the server that holds it. A beat older than 5 s, or of
    a process that no longer runs (killed, its console closed), is taken
    over at once."""
    now = time.time() if now is None else now
    db = store.db
    if db.in_transaction:
        db.commit()
    db.execute("BEGIN IMMEDIATE")
    try:
        beat = read_beat(store)
        if (
            beat is not None
            and beat["nonce"] != nonce
            and now - beat["beat"] <= BEAT_FRESH_S
            and alive(beat["pid"])
        ):
            db.rollback()
            return beat
        db.executemany(
            "INSERT OR REPLACE INTO bc_meta (key, value) VALUES (?, ?)",
            [
                ("instance_pid", str(pid)),
                ("instance_port", "0"),
                ("instance_nonce", nonce),
                ("instance_beat", repr(now)),
            ],
        )
        db.commit()
        return None
    except BaseException:
        db.rollback()
        raise


def running_instance(db_path, now=None):
    """{pid, port, nonce, beat} of a server that runs on this file (its
    beat is fresher than 5 s), or None. Opens the file read-only."""
    from ..store import Store, StoreError

    if not os.path.isfile(db_path):
        return None
    try:
        with contextlib.closing(Store(db_path, readonly=True)) as store:
            if not store.has_v3:
                return None
            beat = read_beat(store)
    except (StoreError, OSError, Exception):  # noqa: BLE001 - a file that is not ours
        return None
    now = time.time() if now is None else now
    if beat is None or now - beat["beat"] > BEAT_FRESH_S:
        return None
    return beat
