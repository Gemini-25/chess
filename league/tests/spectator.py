"""Shared fixtures of the spectator tests (no engine needed).

A real exhibition league (the --quick roster) is created in a temporary
database with a made-up engine build; games are not played but made up
(`synthetic_result`) with the profile hashes the runner would store, so the
broadcast room, the gate and the persistence run for real.
"""

import copy
import json

import common  # noqa: F401  (puts league/ on sys.path)
from cec import exhibition
from cec import openings as openings_mod
from cec.config import SCREEN_DEFAULTS, Config, ScreenSettings
from cec.writer import Writer

BUILD = {"label": "test", "dirty": False, "binary_sha256": "e" * 64, "commit": "test", "binary": "engine"}
START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"


def screen_settings(**overrides):
    data = copy.deepcopy(SCREEN_DEFAULTS)
    data.update(overrides)
    settings = ScreenSettings(data)
    settings.validate()
    return settings


def make_league(db_path, variant="quick", build=BUILD, config=None, new=False):
    """(writer, source, warnings) of an exhibition league in `db_path`."""
    config = config or Config.load()
    writer = Writer(db_path, upgrade=True).start()
    try:
        source, warnings = exhibition.open_league(writer, config, build, variant, new=new)
    except BaseException:
        # A refused league must not leave the writer (and its open file)
        # behind: Windows cannot remove the test folder while it is open.
        writer.close()
        raise
    return writer, source, warnings


def synthetic_moves(plies, start_fen=START_FEN, book=2, lines=3):
    moves = []
    for ply in range(1, plies + 1):
        side = "w" if ply % 2 else "b"
        nodes = 0 if ply <= book else 900 + 10 * ply
        move = {
            "ply": ply,
            "side": side,
            "move": "e2e4" if side == "w" else "e7e5",
            "san": f"m{ply}",
            "fen": start_fen,
            "white_cp": 10,
            "black_cp": -10,
            "score_cp": 10 if side == "w" else -10,
            "score_mate": None,
            "depth": 4,
            "nodes": nodes,
            "pv": "e2e4 e7e5 g1f3",
            "remaining_before": 30000,
            "remaining": 30000 - 100 * ply,
            "book": 1 if ply <= book else 0,
            "realnodes": 5000 if ply <= book else None,
            "ref_cp": 20 + ply,
            "ref_mate": None,
            "ref_depth": 6,
            "ref_nodes": 8000,
            "ref_best": "g1f3",
            "ref_pv": "g1f3 b8c6",
            "loss_cp": 0,
            "extras": {"family": "alphabeta", "stop": "nodes", "qnodes": "77", "secret": "x"},
        }
        if ply <= book:
            move["lines"] = [{"depth": 4, "score_cp": 10, "score_mate": None, "nodes": 0, "pv": "e2e4 e7e5"}]
        else:
            step = nodes // lines
            move["lines"] = [
                {"depth": d + 1, "score_cp": 10 + d, "score_mate": None, "nodes": step * (d + 1) if d < lines - 1 else nodes,
                 "pv": ("d2d4" if d % 2 else "e2e4") + " e7e5"}
                for d in range(lines)
            ]
        moves.append(move)
    return moves


def synthetic_result(source, job, plies=12, result="1-0", termination="adjudication_resign", events=()):
    """A result dict shaped like play_game's, for `job`."""
    white = job["white"]["profile"]
    black = job["black"]["profile"]
    return {
        "job_id": job["job_id"],
        "meta": job.get("meta") or {},
        "white_name": white["name"],
        "black_name": black["name"],
        "white_hash": source.profile_hash(white["name"]),
        "black_hash": source.profile_hash(black["name"]),
        "white_identity": white,
        "black_identity": black,
        "white_kind": "cec",
        "black_kind": "cec",
        "opening_fen": job["opening"]["fen"],
        "opening_id": job["opening"].get("id"),
        "opening_plies": 0,
        "prefix_moves": [],
        "seed": job["seed"],
        "base_budget": job["base_budget"],
        "tournament_permille": 1000,
        "budgets": {"white": {"base": 30000, "inc": 500}, "black": {"base": 30000, "inc": 500},
                    "referee_nodes": 8000, "recheck_nodes": 64000},
        "adjudication": {},
        "referee_mode": "every_move",
        "referee_hash": None,
        "referee_profile": None,
        "armageddon": False,
        "result": result,
        "winner": {"1-0": "w", "0-1": "b"}.get(result),
        "termination": termination,
        "plies": plies,
        "start_fen": job["opening"]["fen"],
        "start_ref_cp": 15,
        "moves": synthetic_moves(plies, job["opening"]["fen"]),
        "events": list(events),
        "errors": [],
        "adjudication_log": [{"ply": plies, "kind": "resign", "confirmed": True}],
        "attempts": 1,
        "engine_build": BUILD,
        "white_nodes": 1,
        "black_nodes": 1,
        "referee_calls": 1,
        "referee_nodes_total": 1,
        "fingerprint": "secret-fingerprint",
        "player_fingerprint": "p",
        "referee_fingerprint": "r",
        "started_at": "2026-12-01T00:00:00Z",
        "wall_ms": 4242,
        "cpu_ms": 4343,
    }


class FakeScheduler:
    """Computes wanted jobs instantly (or not, with `auto=False`)."""

    def __init__(self, source, auto=True, plies=None, results=None):
        self.source = source
        self.auto = auto
        self.plies = plies or (lambda job: 10 + len(job["job_id"]) % 7)
        self.results = results or (lambda job: "1-0")
        self.done = set()
        self.wanted = []
        self.wanted_history = []
        self.ready = []
        self.failed = {}
        self.stop_reason = None
        self.stop_kind = None
        self.paused = False
        self.extra_fields = {}
        self.reports = []

    def stop(self, reason, kind):
        self.stop_reason = reason
        self.stop_kind = kind
        self.reports.append(f"error: computing stopped: {reason}")

    def take_reports(self):
        out, self.reports = self.reports, []
        return out

    def retryable(self):
        return bool(self.failed) or self.stop_kind == "pool_broken"

    def mark_done(self, ids):
        self.done.update(ids)

    def want(self, jobs):
        self.wanted = [job["job_id"] for job in jobs]
        self.wanted_history.append(list(self.wanted))
        self._jobs = {job["job_id"]: job for job in jobs}

    def compute(self, job_ids=None):
        """Makes the given wanted jobs (default: all wanted) finish."""
        for job_id in list(job_ids if job_ids is not None else self.wanted):
            if job_id in self.done or job_id not in getattr(self, "_jobs", {}):
                continue
            job = self._jobs[job_id]
            self.ready.append((job, {"ok": True, "result": synthetic_result(
                self.source, job, self.plies(job), self.results(job))}))
            self.done.add(job_id)

    def pump(self, timeout=0):
        if self.auto and not self.paused:
            self.compute()
        out, self.ready = self.ready, []
        return out

    def is_done(self, job_id):
        return job_id in self.done

    def progress(self, job_ids):
        job_ids = list(job_ids)
        return sum(1 for j in job_ids if j in self.done), len(job_ids)

    def failed_count(self, job_ids=None):
        return len(self.failed)

    def next_retry_in(self):
        return None

    def retry_failed(self):
        pass

    def close(self, cancel=True, wait=False):
        pass


class FakeHub:
    def __init__(self, viewers=1):
        self.messages = []
        self.snapshots = []
        self.watching = viewers

    def publish(self, messages, snapshot):
        self.messages.extend(messages)
        self.snapshots.append(snapshot)

    def viewers(self):
        return self.watching

    def of_type(self, kind, channel=None):
        return [m for ch, m in self.messages if m.get("type") == kind and (channel is None or ch == channel)]

    def dumped(self):
        return json.dumps([m for _ch, m in self.messages], ensure_ascii=False, default=str)


class FakeClock:
    def __init__(self, start=1000.0):
        self.now = start

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds
        return self.now


def make_room(tmp_path, scheduler=None, hub=None, mode="watch", viewers=1, settings=None, writer_source=None,
              **room_args):
    """(room, writer, source, scheduler, hub, clock)."""
    from cec.broadcast.room import Room

    writer, source = writer_source if writer_source else make_league(tmp_path)[:2]
    scheduler = scheduler or FakeScheduler(source)
    hub = hub or FakeHub(viewers)
    clock = FakeClock()
    room = Room(source, scheduler, writer, hub, settings or screen_settings(), mode=mode, monotonic=clock,
                wall=lambda: clock.now, **room_args)
    room.restore()
    return room, writer, source, scheduler, hub, clock


def run_for(room, clock, seconds, step=0.25):
    """Steps the room through `seconds` of fake time."""
    room.step(clock.now)
    t = 0.0
    while t < seconds:
        clock.advance(step)
        t += step
        room.step(clock.now)


def opening_set():
    return openings_mod.load_openings(config=Config.load())
